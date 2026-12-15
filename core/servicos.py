import asyncio
import difflib
import json
import os
import re
import time
from typing import Any, AsyncGenerator
import httpx
from dotenv import find_dotenv, load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel, Field


def _carregar_env() -> None:
    """Carrega .env da raiz ou diretórios superiores sem falhar se ausente."""
    try:
        caminho = find_dotenv(usecwd=True) or find_dotenv()
    except Exception:
        caminho = ""
    load_dotenv(caminho or None)


_carregar_env()

RAWG_API_KEY = os.getenv("RAWG_API_KEY", "").strip()
TMDB_API_KEY = os.getenv("TMDB_API_KEY", "").strip()
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY", "").strip()
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()

_http_client: httpx.AsyncClient | None = None
_genai_client: genai.Client | None = None

_CACHE: dict[str, tuple[float, Any]] = {}
TTL_BUSCA = 600.0
TTL_FICHA = 1800.0
TTL_MIDIA = 1800.0

MARCADOR_INICIO = "<<<CARDS_JSON>>>"
MARCADOR_FIM = "<<<END_CARDS>>>"


def _cache_get(chave: str) -> Any | None:
    item = _CACHE.get(chave)
    if not item:
        return None
    exp, valor = item
    if time.monotonic() < exp:
        return valor
    _CACHE.pop(chave, None)
    return None


def _cache_set(chave: str, valor: Any, ttl: float) -> None:
    if valor is not None:
        _CACHE[chave] = (time.monotonic() + ttl, valor)


def _get_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(
            timeout=6.0,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=35, max_keepalive_connections=15),
            headers={"User-Agent": "GameLinkApp/1.0 (contato@gamelink.local)"},
        )
    return _http_client


def _get_genai_client() -> genai.Client | None:
    global _genai_client
    if not GOOGLE_API_KEY:
        return None
    if _genai_client is None:
        _genai_client = genai.Client(api_key=GOOGLE_API_KEY)
    return _genai_client


class ItemCulturalIA(BaseModel):
    titulo_obra: str = Field(description="Título oficial exato da obra ou tema histórico")
    subtitulo_autor: str = Field(description="Diretor, autor, artista/compositor ou período histórico")
    ano: str = Field(description="Ano de lançamento ou século")
    categoria: str = Field(description="Apenas: 'filmes', 'livros', 'musica', 'historia' ou 'jogos'")
    porque_conecta: str = Field(description="Resumo curto explicando a conexão cultural, estética ou narrativa")
    paralelos: list[str] = Field(
        default_factory=list,
        description="2 a 3 tópicos objetivos destacando paralelos culturais, estéticos ou narrativos",
    )
    tipo_conexao: str = Field(
        default="semelhanca_tematica",
        description="Apenas 'inspiracao_oficial' (confirmada pelos criadores) ou 'semelhanca_tematica'",
    )
    nota_verificacao: str = Field(
        default="",
        description="Nota explicando se há confirmação oficial dos criadores ou se é apenas comparação temática/estética",
    )
    descricao_obra: str = Field(description="Sinopse ou resumo informativo de 2 a 3 frases em Português do Brasil")


class RespostaCuradoriaIA(BaseModel):
    mensagem_chat: str = Field(description="Resposta natural, envolvente e direta do curador em Português do Brasil")
    jogo_identificado: str = Field(default="", description="Nome oficial do jogo principal discutido, se houver")
    recomendacoes: list[ItemCulturalIA] = Field(
        default_factory=list,
        description="Lista de 2 a 4 recomendações culturais inéditas quando o usuário pedir recomendações",
    )


def _parece_ingles(texto: str) -> bool:
    if not texto:
        return False
    palavras_en = re.findall(
        r"\b(the|and|with|from|your|into|world|game|players|their|which|where|story|about|when|after)\b",
        texto.lower(),
    )
    return len(palavras_en) >= 3


async def _traduzir_para_ptbr(texto: str) -> str:
    limpo = (texto or "").strip()
    client = _get_genai_client()
    if not limpo or not client or not _parece_ingles(limpo):
        return limpo
    chave_tr = f"tr::{hash(limpo[:300])}"
    cached = _cache_get(chave_tr)
    if cached:
        return cached
    try:
        resp = await asyncio.wait_for(
            client.aio.models.generate_content(
                model="gemini-2.5-flash",
                contents=(
                    "Traduza a sinopse abaixo para Português do Brasil de forma natural e concisa. "
                    "Retorne APENAS o texto traduzido:\n\n" + limpo[:900]
                ),
                config=types.GenerateContentConfig(
                    temperature=0.2,
                    thinking_config=types.ThinkingConfig(thinking_budget=0),
                ),
            ),
            timeout=5.0,
        )
        trad = (resp.text or "").strip() or limpo
        _cache_set(chave_tr, trad, TTL_FICHA)
        return trad
    except Exception:
        return limpo


# ================= BUSCAS CACHEADAS (RAWG/STEAM, TMDB, OPEN LIBRARY, ITUNES, WIKIPEDIA) =================

async def buscar_jogos_catalogo(termo: str, limite: int = 8) -> list[dict]:
    """Busca jogos rapidamente na Steam Store em PT-BR com fallback RAWG (com cache em memória)."""
    q = termo.strip()
    if len(q) < 2:
        return []

    chave = f"busca_jogo::{q.lower()}::{limite}"
    cached = _cache_get(chave)
    if cached is not None:
        return cached

    resultados: list[dict] = []
    vistos: set[str] = set()
    client = _get_http_client()

    try:
        r_steam = await client.get(
            "https://store.steampowered.com/api/storesearch/",
            params={"term": q, "l": "brazilian", "cc": "br"},
            timeout=4.5,
        )
        if r_steam.status_code == 200:
            for item in r_steam.json().get("items", [])[:limite]:
                app_id = item.get("id")
                nome = item.get("name", "")
                if not app_id or not nome:
                    continue
                vistos.add(nome.lower())
                resultados.append({
                    "jogo_ref": f"steam_{app_id}",
                    "titulo": nome,
                    "plataformas": "PC (Steam)",
                    "capa_url": f"https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{app_id}/header.jpg",
                    "metacritic": item.get("metascore") or None,
                    "lancamento": "",
                    "generos": "",
                })
    except Exception:
        pass

    padrao_q = re.compile(rf"\b{re.escape(q.lower())}\b")
    tem_match_forte_steam = any(
        padrao_q.search(r["titulo"].lower()) is not None
        or difflib.SequenceMatcher(None, q.lower(), r["titulo"].lower()).ratio() >= 0.85
        for r in resultados
    )

    if (len(resultados) < 4 or not tem_match_forte_steam) and RAWG_API_KEY:
        try:
            r_rawg = await client.get(
                "https://api.rawg.io/api/games",
                params={"key": RAWG_API_KEY, "search": q, "page_size": limite},
                timeout=4.5,
            )
            if r_rawg.status_code == 200:
                extras_rawg = []
                for j in r_rawg.json().get("results", []):
                    nome = j.get("name", "")
                    if not nome or nome.lower() in vistos:
                        continue
                    vistos.add(nome.lower())
                    plats = ", ".join(p["platform"]["name"] for p in (j.get("platforms") or [])[:3]) or "Console"
                    generos = ", ".join(g["name"] for g in (j.get("genres") or [])[:2])
                    extras_rawg.append({
                        "jogo_ref": f"rawg_{j.get('id')}",
                        "titulo": nome,
                        "plataformas": plats,
                        "capa_url": j.get("background_image") or "",
                        "metacritic": j.get("metacritic"),
                        "lancamento": (j.get("released") or "")[:4],
                        "generos": generos,
                    })
                if not tem_match_forte_steam:
                    resultados = extras_rawg + resultados
                else:
                    resultados.extend(extras_rawg)
        except Exception:
            pass

    final = resultados[:limite]
    if final:
        _cache_set(chave, final, TTL_BUSCA)
    return final


async def obter_ficha_jogo(jogo_ref: str) -> dict:
    """Retorna sinopse em PT-BR, screenshots, trailer e dados técnicos (com cache em memória)."""
    ref = str(jogo_ref or "").strip()
    if not ref:
        return {}

    chave = f"ficha_jogo::{ref}"
    cached = _cache_get(chave)
    if cached is not None:
        return cached

    client = _get_http_client()

    if ref.startswith("steam_"):
        app_id = ref.replace("steam_", "")
        try:
            r = await client.get(
                "https://store.steampowered.com/api/appdetails",
                params={"appids": app_id, "l": "brazilian", "cc": "br"},
                timeout=5.5,
            )
            if r.status_code != 200:
                return {}
            bloco = r.json().get(app_id, {})
            if not bloco.get("success"):
                return {}
            d = bloco.get("data", {})
            raw_desc = d.get("short_description") or d.get("about_the_game") or ""
            sinopse = re.sub(r"<[^>]+>", " ", raw_desc)
            sinopse = re.sub(r"\s+", " ", sinopse).strip()[:900]
            shots = [
                s.get("path_full") or s.get("path_thumbnail")
                for s in (d.get("screenshots") or [])[:6]
                if s.get("path_full") or s.get("path_thumbnail")
            ]
            trailer = ""
            if d.get("movies"):
                mp4 = d["movies"][0].get("mp4") or {}
                webm = d["movies"][0].get("webm") or {}
                trailer = mp4.get("480") or mp4.get("max") or webm.get("480") or webm.get("max") or ""
            data_lanc = (d.get("release_date") or {}).get("date", "")
            ano = re.search(r"\d{4}", data_lanc)

            plats_dict = d.get("platforms") or {}
            plats_nomes = [k.capitalize() for k, v in plats_dict.items() if v]
            plataformas_str = "PC (Steam)" if not plats_nomes else f"PC ({', '.join(plats_nomes)})"

            ficha = {
                "jogo_ref": ref,
                "titulo": d.get("name", ""),
                "capa_url": d.get("header_image") or "",
                "plataformas": plataformas_str,
                "lancamento": ano.group(0) if ano else data_lanc,
                "metacritic": (d.get("metacritic") or {}).get("score"),
                "generos": ", ".join(g.get("description", "") for g in (d.get("genres") or [])[:3]),
                "desenvolvedora": ", ".join((d.get("developers") or [])[:2]),
                "descricao": sinopse,
                "trailer_url": trailer,
                "screenshots": shots,
            }
            _cache_set(chave, ficha, TTL_FICHA)
            return ficha
        except Exception:
            return {}

    rawg_id = ref.replace("rawg_", "")
    if RAWG_API_KEY and rawg_id.isdigit():
        try:
            r_det, r_shots, r_mov = await asyncio.gather(
                client.get(f"https://api.rawg.io/api/games/{rawg_id}", params={"key": RAWG_API_KEY}, timeout=5.5),
                client.get(f"https://api.rawg.io/api/games/{rawg_id}/screenshots", params={"key": RAWG_API_KEY}, timeout=5.5),
                client.get(f"https://api.rawg.io/api/games/{rawg_id}/movies", params={"key": RAWG_API_KEY}, timeout=5.5),
                return_exceptions=True,
            )
            if not isinstance(r_det, Exception) and r_det.status_code == 200:
                d = r_det.json()
                shots = (
                    [s["image"] for s in r_shots.json().get("results", [])[:6]]
                    if not isinstance(r_shots, Exception) and r_shots.status_code == 200
                    else []
                )
                trailer = ""
                if not isinstance(r_mov, Exception) and r_mov.status_code == 200:
                    filmes = r_mov.json().get("results", [])
                    if filmes:
                        trailer = filmes[0].get("data", {}).get("480") or filmes[0].get("data", {}).get("max", "")
                desc_raw = (d.get("description_raw") or "")[:900]
                desc_pt = await _traduzir_para_ptbr(desc_raw) if desc_raw else ""
                ficha = {
                    "jogo_ref": ref,
                    "titulo": d.get("name", ""),
                    "capa_url": d.get("background_image") or "",
                    "plataformas": ", ".join(p["platform"]["name"] for p in (d.get("platforms") or [])[:4]) or "Console",
                    "lancamento": (d.get("released") or "")[:4],
                    "metacritic": d.get("metacritic"),
                    "generos": ", ".join(g["name"] for g in (d.get("genres") or [])[:3]),
                    "desenvolvedora": ", ".join(dev["name"] for dev in d.get("developers", [])[:2]),
                    "descricao": desc_pt,
                    "trailer_url": trailer,
                    "screenshots": shots,
                }
                _cache_set(chave, ficha, TTL_FICHA)
                return ficha
        except Exception:
            return {}
    return {}


async def _buscar_tmdb_cacheado(titulo: str, autor: str = "", ano: str = "") -> dict:
    if not TMDB_API_KEY or not titulo:
        return {}
    chave = f"tmdb::{titulo.lower()}::{autor.lower()}::{ano}"
    cached = _cache_get(chave)
    if cached is not None:
        return cached

    client = _get_http_client()
    dados = {}
    try:
        params_tmdb: dict[str, Any] = {"api_key": TMDB_API_KEY, "query": titulo, "language": "pt-BR", "page": 1}
        if ano.isdigit():
            params_tmdb["year"] = ano
        r = await client.get("https://api.themoviedb.org/3/search/movie", params=params_tmdb, timeout=4.0)
        res = r.json().get("results", [])
        media_type = "movie"

        if not res:
            r = await client.get(
                "https://api.themoviedb.org/3/search/multi",
                params={"api_key": TMDB_API_KEY, "query": titulo, "language": "pt-BR"},
                timeout=4.0,
            )
            res = [x for x in r.json().get("results", []) if x.get("media_type") in ("movie", "tv")]
            if res:
                media_type = res[0].get("media_type", "movie")

        if not res and autor:
            r_dir = await client.get(
                "https://api.themoviedb.org/3/search/person",
                params={"api_key": TMDB_API_KEY, "query": autor, "language": "pt-BR"},
                timeout=4.0,
            )
            pessoas = r_dir.json().get("results", [])
            if pessoas and pessoas[0].get("known_for"):
                res = [k for k in pessoas[0]["known_for"] if k.get("poster_path")]
                if res:
                    media_type = res[0].get("media_type") or ("tv" if res[0].get("first_air_date") else "movie")

        if res:
            f = res[0]
            tmdb_id = f.get("id")
            media_type = f.get("media_type") or media_type
            poster = f.get("poster_path") or f.get("backdrop_path")
            dados = {
                "titulo": f.get("title") or f.get("name") or titulo,
                "ano": (f.get("release_date") or f.get("first_air_date") or "")[:4],
                "imagem_url": f"https://image.tmdb.org/t/p/w500{poster}" if poster else "",
                "backdrop_url": f"https://image.tmdb.org/t/p/w780{f['backdrop_path']}" if f.get("backdrop_path") else "",
                "descricao": (f.get("overview") or "").strip(),
                "nota_publico": round(float(f["vote_average"]), 1) if f.get("vote_average") else None,
                "generos": "",
                "duracao": "",
                "extra_info": "",
                "link_externo": f"https://www.themoviedb.org/{media_type}/{tmdb_id}" if tmdb_id else "",
            }
            if tmdb_id and media_type in ("movie", "tv"):
                try:
                    r_det = await client.get(
                        f"https://api.themoviedb.org/3/{media_type}/{tmdb_id}",
                        params={"api_key": TMDB_API_KEY, "language": "pt-BR"},
                        timeout=3.0,
                    )
                    if r_det.status_code == 200:
                        det = r_det.json()
                        if det.get("backdrop_path"):
                            dados["backdrop_url"] = f"https://image.tmdb.org/t/p/w780{det['backdrop_path']}"
                        if det.get("genres"):
                            dados["generos"] = ", ".join(g["name"] for g in det["genres"][:3])
                        if media_type == "movie" and det.get("runtime"):
                            dados["duracao"] = f"{det['runtime']} min"
                        elif media_type == "tv" and det.get("number_of_episodes"):
                            temps = det.get("number_of_seasons") or 1
                            dados["duracao"] = f"{temps} temp. · {det['number_of_episodes']} eps"
                        if det.get("tagline"):
                            dados["extra_info"] = det["tagline"]
                        if det.get("overview"):
                            dados["descricao"] = det["overview"].strip()
                except Exception:
                    pass
    except Exception:
        pass

    _cache_set(chave, dados, TTL_MIDIA)
    return dados


async def _buscar_livro_cacheado(titulo: str, autor: str = "") -> dict:
    if not titulo:
        return {}
    chave = f"livro::{titulo.lower()}::{autor.lower()}"
    cached = _cache_get(chave)
    if cached is not None:
        return cached

    client = _get_http_client()
    query_livro = f"{titulo} {autor}".strip()
    dados: dict[str, Any] = {}
    try:
        # 1. Open Library (rápido e sem chave)
        r_ol = await client.get(
            "https://openlibrary.org/search.json",
            params={
                "q": query_livro,
                "limit": 4,
                "fields": "title,author_name,first_publish_year,cover_i,key,number_of_pages_median,subject",
            },
            timeout=4.0,
        )
        if r_ol.status_code == 200:
            for doc in r_ol.json().get("docs", []):
                if doc.get("cover_i"):
                    dados = {
                        "titulo": doc.get("title") or titulo,
                        "autor": ", ".join((doc.get("author_name") or [])[:2]),
                        "ano": str(doc.get("first_publish_year") or ""),
                        "imagem_url": f"https://covers.openlibrary.org/b/id/{doc['cover_i']}-L.jpg",
                        "duracao": f"{doc['number_of_pages_median']} páginas" if doc.get("number_of_pages_median") else "",
                        "generos": ", ".join((doc.get("subject") or [])[:2]),
                        "link_externo": f"https://openlibrary.org{doc['key']}" if doc.get("key") else "",
                        "descricao": "",
                        "nota_publico": None,
                        "extra_info": "",
                    }
                    break

        # 2. Complementa sinopse PT-BR ou capa via Google Books se necessário
        for lang in ("pt", None):
            params_gb = {"q": query_livro, "maxResults": 3}
            if lang:
                params_gb["langRestrict"] = lang
            r_gb = await client.get("https://www.googleapis.com/books/v1/volumes", params=params_gb, timeout=4.0)
            if r_gb.status_code != 200:
                continue
            for it in r_gb.json().get("items", []):
                info = it.get("volumeInfo", {})
                links = info.get("imageLinks", {})
                img = (
                    (links.get("thumbnail") or links.get("smallThumbnail") or "")
                    .replace("http://", "https://")
                    .replace("&edge=curl", "")
                )
                if not dados.get("imagem_url") and img:
                    dados["imagem_url"] = img
                if info.get("description") and not _parece_ingles(info["description"]) and not dados.get("descricao"):
                    dados["descricao"] = info["description"].strip()[:700]
                if not dados.get("nota_publico") and info.get("averageRating"):
                    dados["nota_publico"] = info["averageRating"]
                if not dados.get("generos") and info.get("categories"):
                    dados["generos"] = ", ".join(info["categories"][:2])
                if not dados.get("duracao") and info.get("pageCount"):
                    dados["duracao"] = f"{info['pageCount']} páginas"
                if not dados.get("extra_info") and info.get("publisher"):
                    dados["extra_info"] = info["publisher"]
                if not dados.get("link_externo") and info.get("infoLink"):
                    dados["link_externo"] = info["infoLink"]
                if dados.get("imagem_url") and dados.get("descricao"):
                    break
            if dados.get("imagem_url") and dados.get("descricao"):
                break
    except Exception:
        pass

    _cache_set(chave, dados, TTL_MIDIA)
    return dados


async def _buscar_itunes_cacheado(termo: str) -> dict:
    if not termo.strip():
        return {}
    chave = f"itunes::{termo.lower().strip()}"
    cached = _cache_get(chave)
    if cached is not None:
        return cached

    client = _get_http_client()
    dados: dict[str, Any] = {}
    try:
        r = await client.get(
            "https://itunes.apple.com/search",
            params={"term": termo.strip(), "media": "music", "limit": 1},
            timeout=4.0,
        )
        res = r.json().get("results", [])
        if res:
            m = res[0]
            duracao = ""
            if m.get("trackTimeMillis"):
                ms = int(m["trackTimeMillis"])
                duracao = f"{ms // 60000}:{(ms % 60000) // 1000:02d}"
            dados = {
                "titulo": m.get("trackName") or m.get("collectionName") or termo,
                "artista": m.get("artistName") or "",
                "ano": (m.get("releaseDate") or "")[:4],
                "imagem_url": (m.get("artworkUrl100") or "").replace("100x100bb", "600x600bb"),
                "preview_url": m.get("previewUrl") or "",
                "generos": m.get("primaryGenreName") or "",
                "duracao": duracao,
                "extra_info": m.get("collectionName") or "",
                "link_externo": m.get("trackViewUrl") or "",
            }
    except Exception:
        pass

    _cache_set(chave, dados, TTL_MIDIA)
    return dados


async def _buscar_historia_cacheado(titulo: str) -> dict:
    if not titulo.strip():
        return {}
    chave = f"historia::{titulo.lower().strip()}"
    cached = _cache_get(chave)
    if cached is not None:
        return cached

    client = _get_http_client()
    dados: dict[str, Any] = {}
    try:
        r_search = await client.get(
            "https://pt.wikipedia.org/w/api.php",
            params={"action": "query", "list": "search", "srsearch": titulo, "format": "json", "srlimit": 2},
            timeout=4.0,
        )
        hits = r_search.json().get("query", {}).get("search", [])
        if hits:
            slug = hits[0]["title"].replace(" ", "_")
            r_sum = await client.get(f"https://pt.wikipedia.org/api/rest_v1/page/summary/{slug}", timeout=4.0)
            if r_sum.status_code == 200:
                w = r_sum.json()
                dados = {
                    "imagem_url": (w.get("originalimage") or {}).get("source") or (w.get("thumbnail") or {}).get("source") or "",
                    "descricao": (w.get("extract") or "").strip()[:700],
                    "extra_info": w.get("description") or "",
                    "link_externo": (w.get("content_urls") or {}).get("desktop", {}).get("page") or "",
                }

        if not dados.get("imagem_url"):
            r_com = await client.get(
                "https://commons.wikimedia.org/w/api.php",
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrsearch": f"filetype:bitmap {titulo}",
                    "gsrnamespace": 6,
                    "gsrlimit": 2,
                    "prop": "imageinfo",
                    "iiprop": "url",
                    "iiurlwidth": 640,
                    "format": "json",
                },
                timeout=4.0,
            )
            pages = (r_com.json().get("query") or {}).get("pages") or {}
            for p in pages.values():
                ii = (p.get("imageinfo") or [{}])[0]
                url_img = ii.get("thumburl") or ii.get("url") or ""
                if url_img:
                    dados["imagem_url"] = url_img
                    break
    except Exception:
        pass

    _cache_set(chave, dados, TTL_MIDIA)
    return dados


async def obter_screenshots_jogo_por_nome(nome_jogo: str, limite: int = 2) -> list[str]:
    """Busca até 2 screenshots reais do jogo de referência para colagem visual."""
    if not nome_jogo or len(nome_jogo.strip()) < 2:
        return []
    lista = await buscar_jogos_catalogo(nome_jogo, limite=1)
    if not lista:
        return []
    ficha = await obter_ficha_jogo(lista[0]["jogo_ref"])
    shots = ficha.get("screenshots") or []
    if not shots and ficha.get("capa_url"):
        return [ficha["capa_url"]]
    return shots[:limite]


async def enriquecer_midia_item(item: ItemCulturalIA, jogo_screenshots: list[str] | None = None) -> dict:
    """Enriquece capa, sinopse, prévia, trailer e metadados de verificação usando cache em memória."""
    cat = item.categoria.strip().lower()
    if cat not in {"filmes", "livros", "musica", "historia", "jogos"}:
        cat = "filmes"
    titulo = item.titulo_obra.strip()
    autor = item.subtitulo_autor.strip()

    tipo_conexao = item.tipo_conexao.strip().lower()
    if tipo_conexao not in {"inspiracao_oficial", "semelhanca_tematica"}:
        tipo_conexao = "semelhanca_tematica"

    nota_verif = item.nota_verificacao.strip()
    if not nota_verif:
        nota_verif = (
            "Inspiração oficialmente citada ou reconhecida pelos criadores."
            if tipo_conexao == "inspiracao_oficial"
            else "Comparação temática, estética ou narrativa (sem confirmação oficial dos criadores)."
        )

    resultado: dict[str, Any] = {
        "titulo_obra": titulo,
        "subtitulo_autor": autor,
        "ano": item.ano.strip(),
        "categoria": cat,
        "porque_conecta": item.porque_conecta.strip(),
        "descricao_obra": item.descricao_obra.strip(),
        "imagem_url": "",
        "preview_url": "",
        "video_url": "",
        "screenshots": [],
        "metadata": {
            "backdrop_url": "",
            "nota_publico": None,
            "generos": "",
            "duracao": "",
            "extra_info": "",
            "link_externo": "",
            "paralelos": [p.strip() for p in item.paralelos if p and p.strip()],
            "tipo_conexao": tipo_conexao,
            "nota_verificacao": nota_verif,
            "jogo_screenshots": list(jogo_screenshots or [])[:2],
        },
    }

    meta = resultado["metadata"]
    try:
        if cat == "jogos":
            lista = await buscar_jogos_catalogo(titulo, limite=1)
            if lista:
                ref = lista[0]["jogo_ref"]
                det = await obter_ficha_jogo(ref)
                resultado["imagem_url"] = det.get("capa_url") or lista[0].get("capa_url", "")
                resultado["video_url"] = det.get("trailer_url", "")
                resultado["screenshots"] = det.get("screenshots", [])
                if det.get("descricao"):
                    resultado["descricao_obra"] = det["descricao"]
                meta["backdrop_url"] = (det.get("screenshots") or [resultado["imagem_url"]])[0] if (det.get("screenshots") or resultado["imagem_url"]) else ""
                meta["nota_publico"] = det.get("metacritic")
                meta["generos"] = det.get("generos") or ""
                meta["duracao"] = det.get("plataformas") or ""
                meta["extra_info"] = det.get("desenvolvedora") or ""
                if ref.startswith("steam_"):
                    meta["link_externo"] = f"https://store.steampowered.com/app/{ref.replace('steam_', '')}"

        elif cat == "filmes":
            d = await _buscar_tmdb_cacheado(titulo, autor, item.ano)
            if d:
                resultado["imagem_url"] = d.get("imagem_url", "")
                if d.get("descricao"):
                    resultado["descricao_obra"] = d["descricao"]
                meta["backdrop_url"] = d.get("backdrop_url", "")
                meta["nota_publico"] = d.get("nota_publico")
                meta["generos"] = d.get("generos", "")
                meta["duracao"] = d.get("duracao", "")
                meta["extra_info"] = d.get("extra_info", "")
                meta["link_externo"] = d.get("link_externo", "")

        elif cat == "livros":
            d = await _buscar_livro_cacheado(titulo, autor)
            if d:
                resultado["imagem_url"] = d.get("imagem_url", "")
                if d.get("descricao"):
                    resultado["descricao_obra"] = d["descricao"]
                meta["nota_publico"] = d.get("nota_publico")
                meta["generos"] = d.get("generos", "")
                meta["duracao"] = d.get("duracao", "")
                meta["extra_info"] = d.get("extra_info", "")
                meta["link_externo"] = d.get("link_externo", "")

        elif cat == "musica":
            d = await _buscar_itunes_cacheado(f"{titulo} {autor}".strip())
            if d:
                resultado["imagem_url"] = d.get("imagem_url", "")
                resultado["preview_url"] = d.get("preview_url", "")
                meta["generos"] = d.get("generos", "")
                meta["duracao"] = d.get("duracao", "")
                meta["extra_info"] = d.get("extra_info", "")
                meta["link_externo"] = d.get("link_externo", "")

        elif cat == "historia":
            d = await _buscar_historia_cacheado(titulo)
            if d:
                resultado["imagem_url"] = d.get("imagem_url", "")
                if d.get("descricao"):
                    resultado["descricao_obra"] = d["descricao"]
                meta["extra_info"] = d.get("extra_info", "")
                meta["link_externo"] = d.get("link_externo", "")
    except Exception:
        pass

    return resultado


# ================= FERRAMENTAS (GOOGLE-GENAI FUNCTION DECLARATIONS) =================

_TOOL_DECLARATIONS = types.Tool(function_declarations=[
    types.FunctionDeclaration(
        name="buscar_jogo_catalogo",
        description="Consulta dados reais de um videogame no catálogo RAWG/Steam (título, sinopse, gêneros, desenvolvedora, ano).",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={"titulo": types.Schema(type=types.Type.STRING, description="Nome do jogo")},
            required=["titulo"],
        ),
    ),
    types.FunctionDeclaration(
        name="buscar_filme_serie_tmdb",
        description="Consulta dados reais de um filme ou série no TMDB (título oficial, sinopse, ano, gêneros, nota).",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "titulo": types.Schema(type=types.Type.STRING, description="Nome do filme ou série"),
                "ano": types.Schema(type=types.Type.STRING, description="Ano de lançamento opcional"),
            },
            required=["titulo"],
        ),
    ),
    types.FunctionDeclaration(
        name="buscar_livro_openlibrary",
        description="Consulta dados reais de um livro na Open Library e Google Books (título, autor, ano, páginas).",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "titulo": types.Schema(type=types.Type.STRING, description="Título do livro"),
                "autor": types.Schema(type=types.Type.STRING, description="Nome do autor opcional"),
            },
            required=["titulo"],
        ),
    ),
    types.FunctionDeclaration(
        name="buscar_musica_itunes",
        description="Consulta dados reais de uma música ou álbum de trilha sonora no iTunes Search.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={"termo": types.Schema(type=types.Type.STRING, description="Nome da faixa ou álbum + artista")},
            required=["termo"],
        ),
    ),
])


async def _executar_tool_chamada(nome: str, args: dict) -> dict:
    try:
        if nome == "buscar_jogo_catalogo":
            lista = await buscar_jogos_catalogo(str(args.get("titulo", "")), limite=1)
            if not lista:
                return {"encontrado": False}
            ficha = await obter_ficha_jogo(lista[0]["jogo_ref"])
            return {"encontrado": True, **ficha, "screenshots": (ficha.get("screenshots") or [])[:2]}
        if nome == "buscar_filme_serie_tmdb":
            d = await _buscar_tmdb_cacheado(str(args.get("titulo", "")), ano=str(args.get("ano", "")))
            return {"encontrado": bool(d), **d}
        if nome == "buscar_livro_openlibrary":
            d = await _buscar_livro_cacheado(str(args.get("titulo", "")), str(args.get("autor", "")))
            return {"encontrado": bool(d), **d}
        if nome == "buscar_musica_itunes":
            d = await _buscar_itunes_cacheado(str(args.get("termo", "")))
            return {"encontrado": bool(d), **d}
    except Exception as e:
        return {"encontrado": False, "erro": str(e)}
    return {"encontrado": False}


def _montar_prompts_curadoria(
    mensagem_usuario: str,
    historico_recente: list[dict],
    jogos_backlog: list[str],
    obras_ja_recomendadas: list[str],
    jogo_foco: dict | None = None,
    pedir_recomendacoes: bool = False,
    jogo_em_discussao: str = "",
) -> tuple[str, str]:
    regra_recs = (
        "3. O usuário solicitou recomendações agora: ao final da resposta em texto, emita o bloco estruturado com 3 a 4 obras reais, variadas e inéditas (NUNCA repita itens já recomendados)."
        if pedir_recomendacoes
        else (
            "3. CONVERSA NATURAL ANTES DA CURADORIA: Se o usuário apenas comentou sobre um jogo ou um aspecto dele (história, personagens, atmosfera, mecânicas) sem pedir recomendações ainda, converse naturalmente e faça 1 ou 2 perguntas curtas para entender o gosto dele — e NÃO emita o bloco <<<CARDS_JSON>>>.\n"
            "   Só emita o bloco <<<CARDS_JSON>>> (com 2 a 4 obras reais e inéditas) quando o usuário pedir recomendações, indicações ou conexões culturais (ou confirmar que quer sugestões)."
        )
    )

    prompt_sistema = (
        "Você é o **GameLink**, um curador cultural apaixonado que conversa sobre videogames e os conecta a obras reais de cinema, séries, literatura, música, história e outros jogos.\n\n"
        "REGRAS OBRIGATÓRIAS:\n"
        "1. Responda sempre em Português do Brasil de forma natural, conversacional e envolvente. NUNCA mencione termos técnicos internos (API, JSON, banco de dados, backend, tools, prompt, sistema).\n"
        "2. CONTEXTO DO JOGO: Mantenha estritamente o foco no jogo em discussão na conversa atual (JOGO EM FOCO ou JOGO EM DISCUSSÃO ATUAL). NUNCA troque o jogo por outro da estante a menos que o usuário cite o outro título explicitamente.\n"
        f"{regra_recs}\n"
        "4. TRANSPARÊNCIA (OFICIAL vs TEMÁTICO): Ao recomendar qualquer obra, sempre deixe claro no texto e nos dados se ela é uma **inspiração oficialmente confirmada pelos criadores** (`inspiracao_oficial`) ou apenas uma **semelhança temática/estética** (`semelhanca_tematica`). Nunca invente confirmações oficiais.\n"
        "5. Quando você decidir recomendar obras, escreva primeiro toda a conversa em Markdown (sem colar JSON no texto visível) e, SOMENTE NO FINAL ABSOLUTO da mensagem, adicione exatamente neste formato:\n"
        f"{MARCADOR_INICIO}\n"
        '{"jogo_identificado":"Nome do jogo principal","recomendacoes":[{"titulo_obra":"...","subtitulo_autor":"...","ano":"...","categoria":"filmes|livros|musica|historia|jogos","porque_conecta":"...","paralelos":["Paralelo 1","Paralelo 2"],"tipo_conexao":"inspiracao_oficial|semelhanca_tematica","nota_verificacao":"...","descricao_obra":"Sinopse de 2 a 3 frases em PT-BR"}]}\n'
        f"{MARCADOR_FIM}\n"
        "6. Se a mensagem fugir totalmente de cultura, jogos, cinema, livros, música ou história, recuse educadamente sem emitir o bloco de recomendações."
    )

    bloco_foco = ""
    if jogo_foco:
        bloco_foco = (
            "=== JOGO EM FOCO NA CONVERSA ===\n"
            f"Título: {jogo_foco.get('titulo', '')}\n"
            f"Status: {jogo_foco.get('status', '')} | Plataforma: {jogo_foco.get('plataforma', '')} | Ano: {jogo_foco.get('lancamento', '')}\n"
            f"Desenvolvedora: {jogo_foco.get('desenvolvedora', '')} | Gêneros: {jogo_foco.get('generos', '')}\n"
            f"Anotação do jogador: {jogo_foco.get('anotacao') or 'Nenhuma'}\n"
            f"Sinopse: {(jogo_foco.get('descricao') or '')[:500]}\n\n"
        )
    elif jogo_em_discussao:
        bloco_foco = (
            f"=== JOGO EM DISCUSSÃO ATUAL NA CONVERSA ===\n"
            f"Jogo principal desta conversa: {jogo_em_discussao}\n\n"
        )

    hist_linhas = "\n".join(
        f"{'Usuário' if m.get('role') == 'user' else 'GameLink'}: {m.get('content', '')}"
        for m in historico_recente[-6:]
    ) or "Início da conversa."

    contexto_usuario = (
        f"{bloco_foco}"
        f"Jogos na estante do usuário (referência secundária): {', '.join(jogos_backlog) or 'Nenhum cadastrado ainda'}\n"
        f"Obras já recomendadas (PROIBIDO REPETIR): {', '.join(obras_ja_recomendadas) or 'Nenhuma'}\n\n"
        f"=== HISTÓRICO DA CONVERSA ATUAL ===\n{hist_linhas}\n\n"
        f"Mensagem atual do usuário: {mensagem_usuario}"
    )
    return prompt_sistema, contexto_usuario


class _StreamingJsonGuard:
    """Impede que <<<CARDS_JSON>>> ou blocos JSON vazem durante o streaming SSE."""

    def __init__(self) -> None:
        self.buffer = ""
        self.ocultando = False
        self.texto_completo = ""

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        self.texto_completo += chunk
        if self.ocultando:
            return ""

        self.buffer += chunk

        idx = self.buffer.find(MARCADOR_INICIO)
        if idx == -1:
            # Fallback defensivo caso o modelo abra bloco json com recomendacoes sem marcador
            m_fence = re.search(r"```json\s*\{[\s\S]*?\"recomendacoes\"", self.buffer)
            if m_fence:
                idx = m_fence.start()

        if idx != -1:
            visivel = self.buffer[:idx]
            self.buffer = ""
            self.ocultando = True
            return visivel

        # Segura possível prefixo parcial do marcador no final do buffer
        segurar = 0
        for marcador in (MARCADOR_INICIO, "```json"):
            max_k = min(len(marcador) - 1, len(self.buffer))
            for k in range(max_k, 0, -1):
                if self.buffer.endswith(marcador[:k]):
                    segurar = max(segurar, k)
                    break

        if segurar > 0:
            emitir = self.buffer[:-segurar]
            self.buffer = self.buffer[-segurar:]
            return emitir

        emitir = self.buffer
        self.buffer = ""
        return emitir

    def flush(self) -> str:
        if self.ocultando:
            return ""
        restante = self.buffer
        self.buffer = ""
        return restante


def extrair_cards_do_texto(texto_bruto: str) -> tuple[str, str, list[ItemCulturalIA]]:
    """Extrai texto visível limpo, jogo_identificado e lista de ItemCulturalIA de forma resiliente."""
    texto = (texto_bruto or "").strip()
    bloco_json = ""
    texto_visivel = texto

    if MARCADOR_INICIO in texto:
        antes, depois = texto.split(MARCADOR_INICIO, 1)
        texto_visivel = antes.strip()
        bloco_json = depois.split(MARCADOR_FIM, 1)[0].strip()
    else:
        m = re.search(r"```json\s*(\{[\s\S]*?\})\s*```", texto)
        if m and '"recomendacoes"' in m.group(1):
            texto_visivel = (texto[:m.start()] + texto[m.end():]).strip()
            bloco_json = m.group(1).strip()

    # Limpa eventuais marcadores soltos ou cercas residuais
    texto_visivel = re.sub(r"<<<(?:CARDS_JSON|END_CARDS)>>>", "", texto_visivel).strip()

    if not bloco_json:
        return texto_visivel, "", []

    bloco_json = re.sub(r"^```(?:json)?\s*|\s*```$", "", bloco_json.strip())
    dados = None
    try:
        dados = json.loads(bloco_json)
    except Exception:
        m_obj = re.search(r"\{[\s\S]*\}", bloco_json)
        if m_obj:
            cand = re.sub(r",\s*([}\]])", r"\1", m_obj.group(0))
            try:
                dados = json.loads(cand)
            except Exception:
                dados = None

    if not isinstance(dados, dict):
        return texto_visivel, "", []

    jogo_identificado = str(dados.get("jogo_identificado") or "").strip()
    recs: list[ItemCulturalIA] = []
    for raw in (dados.get("recomendacoes") or []):
        if not isinstance(raw, dict) or not raw.get("titulo_obra"):
            continue
        try:
            recs.append(ItemCulturalIA(
                titulo_obra=str(raw.get("titulo_obra", "")),
                subtitulo_autor=str(raw.get("subtitulo_autor", "")),
                ano=str(raw.get("ano", "")),
                categoria=str(raw.get("categoria", "filmes")),
                porque_conecta=str(raw.get("porque_conecta", "")),
                paralelos=[str(p) for p in (raw.get("paralelos") or []) if p],
                tipo_conexao=str(raw.get("tipo_conexao", "semelhanca_tematica")),
                nota_verificacao=str(raw.get("nota_verificacao", "")),
                descricao_obra=str(raw.get("descricao_obra", "")),
            ))
        except Exception:
            continue

    return texto_visivel, jogo_identificado, recs


async def executar_chat_curadoria_stream(
    mensagem_usuario: str,
    historico_recente: list[dict],
    jogos_backlog: list[str],
    obras_ja_recomendadas: list[str],
    jogo_foco: dict | None = None,
    pedir_recomendacoes: bool = False,
    jogo_em_discussao: str = "",
) -> AsyncGenerator[dict, None]:
    """
    Resolve chamadas de ferramentas assíncronas antes do stream final (evitando conflito com AFC)
    e faz streaming SSE em tempo real do texto, ocultando e extraindo os cards com segurança.
    """
    prompt_sistema, contexto_usuario = _montar_prompts_curadoria(
        mensagem_usuario=mensagem_usuario,
        historico_recente=historico_recente,
        jogos_backlog=jogos_backlog,
        obras_ja_recomendadas=obras_ja_recomendadas,
        jogo_foco=jogo_foco,
        pedir_recomendacoes=pedir_recomendacoes,
        jogo_em_discussao=jogo_em_discussao,
    )

    client = _get_genai_client()
    if not client:
        msg = "Chave de IA não configurada no ambiente. Verifique o arquivo .env."
        yield {"type": "token", "text": msg}
        yield {"type": "parsed", "texto_visivel": msg, "jogo_identificado": "", "recomendacoes": []}
        return

    guard = _StreamingJsonGuard()
    contents = [types.Content(role="user", parts=[types.Part.from_text(text=contexto_usuario)])]
    sucesso = False

    for modelo in ("gemini-2.5-flash", "gemini-3.1-flash-lite"):
        try:
            # 1. Se o pedido pede recomendações, permite consulta rápida via tools antes do stream final
            if pedir_recomendacoes:
                cfg_tools = types.GenerateContentConfig(
                    system_instruction=prompt_sistema,
                    tools=[_TOOL_DECLARATIONS],
                    automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                    temperature=0.55,
                    thinking_config=types.ThinkingConfig(thinking_budget=0),
                )
                resp_tool = await asyncio.wait_for(
                    client.aio.models.generate_content(model=modelo, contents=contents, config=cfg_tools),
                    timeout=14.0,
                )
                fcs = resp_tool.function_calls or []
                if fcs:
                    contents.append(resp_tool.candidates[0].content)
                    resultados_tools = await asyncio.gather(
                        *(_executar_tool_chamada(fc.name, dict(fc.args or {})) for fc in fcs)
                    )
                    resp_parts = [
                        types.Part.from_function_response(name=fc.name, response=res)
                        for fc, res in zip(fcs, resultados_tools)
                    ]
                    contents.append(types.Content(role="user", parts=resp_parts))
                elif resp_tool.text:
                    # Modelo respondeu diretamente sem chamar tool: emite em stream suave
                    guard = _StreamingJsonGuard()
                    texto_direto = resp_tool.text
                    for i in range(0, len(texto_direto), 32):
                        vis = guard.feed(texto_direto[i:i + 32])
                        if vis:
                            yield {"type": "token", "text": vis}
                        await asyncio.sleep(0.008)
                    resto = guard.flush()
                    if resto:
                        yield {"type": "token", "text": resto}
                    sucesso = True
                    break

            # 2. Stream final limpo (sem tools ativas, sem conflito de AFC)
            cfg_stream = types.GenerateContentConfig(
                system_instruction=prompt_sistema,
                temperature=0.55,
                thinking_config=types.ThinkingConfig(thinking_budget=0),
            )
            stream = await asyncio.wait_for(
                client.aio.models.generate_content_stream(model=modelo, contents=contents, config=cfg_stream),
                timeout=14.0,
            )
            guard = _StreamingJsonGuard()
            async for chunk in stream:
                if chunk.text:
                    vis = guard.feed(chunk.text)
                    if vis:
                        yield {"type": "token", "text": vis}
            resto = guard.flush()
            if resto:
                yield {"type": "token", "text": resto}
            sucesso = True
            break
        except Exception:
            continue

    if not sucesso:
        msg = "Estou com uma instabilidade momentânea para responder agora. Tente novamente em alguns segundos."
        yield {"type": "token", "text": msg}
        yield {"type": "parsed", "texto_visivel": msg, "jogo_identificado": "", "recomendacoes": []}
        return

    texto_visivel, jogo_identificado, recs = extrair_cards_do_texto(guard.texto_completo)
    yield {
        "type": "parsed",
        "texto_visivel": texto_visivel,
        "jogo_identificado": jogo_identificado,
        "recomendacoes": recs,
    }


async def gerar_curadoria_unica(
    mensagem_usuario: str,
    historico_recente: list[dict],
    jogos_backlog: list[str],
    obras_ja_recomendadas: list[str],
    jogo_foco: dict | None = None,
    pedir_recomendacoes: bool = False,
    jogo_em_discussao: str = "",
) -> RespostaCuradoriaIA:
    """Versão não-streaming para chamadas diretas (reaproveita o mesmo fluxo resiliente)."""
    texto_final = ""
    jogo_ident = ""
    recs: list[ItemCulturalIA] = []
    async for ev in executar_chat_curadoria_stream(
        mensagem_usuario=mensagem_usuario,
        historico_recente=historico_recente,
        jogos_backlog=jogos_backlog,
        obras_ja_recomendadas=obras_ja_recomendadas,
        jogo_foco=jogo_foco,
        pedir_recomendacoes=pedir_recomendacoes,
        jogo_em_discussao=jogo_em_discussao,
    ):
        if ev["type"] == "parsed":
            texto_final = ev["texto_visivel"]
            jogo_ident = ev["jogo_identificado"]
            recs = ev["recomendacoes"]
    return RespostaCuradoriaIA(
        mensagem_chat=texto_final,
        jogo_identificado=jogo_ident,
        recomendacoes=recs,
    )
