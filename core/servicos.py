import asyncio
import difflib
import json
import os
import re
import time
import unicodedata
from typing import Any, AsyncGenerator
import httpx
from dotenv import find_dotenv, load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel, Field


def _carregar_env() -> None:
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

MODELOS_GEMINI_CADEIA = (
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash",
)

MODELOS_GROQ_CADEIA = (
    "openai/gpt-oss-120b",
    "qwen/qwen3.8-27b",
    "openai/gpt-oss-20b",
)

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


def _normalizar_texto(s: str) -> str:
    txt = unicodedata.normalize("NFKD", (s or "")).encode("ascii", "ignore").decode("ascii")
    txt = re.sub(r"[^a-z0-9\s]", " ", txt.lower())
    return re.sub(r"\s+", " ", txt).strip()


def _titulo_bate(pedido: str, encontrado: str, min_ratio: float = 0.68) -> bool:
    p = _normalizar_texto(pedido)
    e = _normalizar_texto(encontrado)
    if not p or not e:
        return False
    if len(p) >= 4 and (p in e or e in p):
        return True
    return difflib.SequenceMatcher(None, p, e).ratio() >= min_ratio


class ItemCulturalIA(BaseModel):
    titulo_obra: str = Field(description="Titulo oficial exato da obra ou tema historico")
    subtitulo_autor: str = Field(description="Diretor, autor, artista/compositor ou periodo historico")
    ano: str = Field(description="Ano de lancamento ou seculo")
    categoria: str = Field(description="Apenas: 'filmes', 'livros', 'musica', 'historia' ou 'jogos'")
    porque_conecta: str = Field(description="Explicacao clara da relacao tematica, estetica ou narrativa com o jogo")
    curiosidade_cultural: str = Field(
        default="",
        description="Fato real, referencia historica, mitologica, folclorica ou bastidor de producao ligado a obra",
    )
    paralelos: list[str] = Field(
        default_factory=list,
        description="2 a 4 topicos objetivos destacando paralelos culturais, esteticos ou narrativos",
    )
    tipo_conexao: str = Field(
        default="semelhanca_tematica",
        description="Apenas 'inspiracao_oficial' (confirmada pelos criadores) ou 'semelhanca_tematica'",
    )
    nota_verificacao: str = Field(
        default="",
        description="Nota explicando se ha confirmacao oficial dos criadores ou se e comparacao tematica/estetica",
    )
    descricao_obra: str = Field(description="Sinopse ou resumo informativo de 2 a 3 frases em Portugues do Brasil")


class RespostaCuradoriaIA(BaseModel):
    mensagem_chat: str = Field(description="Resposta natural, curiosa e inspiracional do curador em Portugues do Brasil")
    jogo_identificado: str = Field(default="", description="Nome oficial do jogo principal discutido, se houver")
    sugestoes_followup: list[str] = Field(
        default_factory=list,
        description="2 a 3 sugestoes curtas (ate 42 caracteres) para continuar a exploracao cultural",
    )
    recomendacoes: list[ItemCulturalIA] = Field(
        default_factory=list,
        description="Lista de recomendacoes culturais variadas e verificaveis",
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
    if not limpo or not _parece_ingles(limpo):
        return limpo
    chave_tr = f"tr::{hash(limpo[:300])}"
    cached = _cache_get(chave_tr)
    if cached:
        return cached

    client = _get_genai_client()
    if client:
        for modelo in MODELOS_GEMINI_CADEIA:
            try:
                resp = await asyncio.wait_for(
                    client.aio.models.generate_content(
                        model=modelo,
                        contents=(
                            "Traduza a sinopse abaixo para Portugues do Brasil de forma natural e concisa. "
                            "Retorne APENAS o texto traduzido:\n\n" + limpo[:900]
                        ),
                        config=types.GenerateContentConfig(temperature=0.2),
                    ),
                    timeout=4.5,
                )
                trad = (resp.text or "").strip()
                if trad:
                    _cache_set(chave_tr, trad, TTL_FICHA)
                    return trad
            except Exception:
                continue

    trad_groq = await _fallback_groq_texto(
        "Traduza para Portugues do Brasil de forma natural e concisa. Retorne APENAS o texto traduzido.",
        limpo[:900],
    )
    if trad_groq:
        _cache_set(chave_tr, trad_groq, TTL_FICHA)
        return trad_groq
    return limpo


# ================= BUSCAS CACHEADAS E VALIDADAS =================

async def buscar_jogos_catalogo(termo: str, limite: int = 8) -> list[dict]:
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
            timeout=4.0,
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
                timeout=4.0,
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
                timeout=5.0,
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
                client.get(f"https://api.rawg.io/api/games/{rawg_id}", params={"key": RAWG_API_KEY}, timeout=5.0),
                client.get(f"https://api.rawg.io/api/games/{rawg_id}/screenshots", params={"key": RAWG_API_KEY}, timeout=5.0),
                client.get(f"https://api.rawg.io/api/games/{rawg_id}/movies", params={"key": RAWG_API_KEY}, timeout=5.0),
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
    chave = f"tmdb_v3::{titulo.lower()}::{autor.lower()}::{ano}"
    cached = _cache_get(chave)
    if cached is not None:
        return cached

    client = _get_http_client()
    dados: dict[str, Any] = {}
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

        escolhido = None
        for cand in res[:5]:
            nomes_cand = [
                cand.get("title") or "",
                cand.get("original_title") or "",
                cand.get("name") or "",
                cand.get("original_name") or "",
            ]
            if any(_titulo_bate(titulo, n) for n in nomes_cand if n):
                escolhido = cand
                break

        if escolhido:
            tmdb_id = escolhido.get("id")
            media_type = escolhido.get("media_type") or media_type
            poster = escolhido.get("poster_path") or escolhido.get("backdrop_path")
            if poster:
                dados = {
                    "titulo": escolhido.get("title") or escolhido.get("name") or titulo,
                    "ano": (escolhido.get("release_date") or escolhido.get("first_air_date") or "")[:4],
                    "imagem_url": f"https://image.tmdb.org/t/p/w500{poster}",
                    "backdrop_url": f"https://image.tmdb.org/t/p/w780{escolhido['backdrop_path']}" if escolhido.get("backdrop_path") else "",
                    "descricao": (escolhido.get("overview") or "").strip(),
                    "nota_publico": round(float(escolhido["vote_average"]), 1) if escolhido.get("vote_average") else None,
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
                            timeout=3.5,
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
    chave = f"livro_v3::{titulo.lower()}::{autor.lower()}"
    cached = _cache_get(chave)
    if cached is not None:
        return cached

    client = _get_http_client()
    titulo_curto = titulo.split(":")[0].split("(")[0].strip()
    consultas = [f"{titulo} {autor}".strip(), titulo, titulo_curto]
    consultas_unicas = []
    for c in consultas:
        if c and c.lower() not in {x.lower() for x in consultas_unicas}:
            consultas_unicas.append(c)

    dados: dict[str, Any] = {}
    try:
        for q_ol in consultas_unicas[:2]:
            r_ol = await client.get(
                "https://openlibrary.org/search.json",
                params={
                    "q": q_ol,
                    "limit": 5,
                    "fields": "title,author_name,first_publish_year,cover_i,key,number_of_pages_median,subject",
                },
                timeout=4.0,
            )
            if r_ol.status_code == 200:
                for doc in r_ol.json().get("docs", []):
                    doc_titulo = doc.get("title") or ""
                    if doc.get("cover_i") and (_titulo_bate(titulo, doc_titulo) or _titulo_bate(titulo_curto, doc_titulo)):
                        dados = {
                            "titulo": doc_titulo,
                            "autor": ", ".join((doc.get("author_name") or [])[:2]),
                            "ano": str(doc.get("first_publish_year") or ""),
                            "imagem_url": f"https://covers.openlibrary.org/b/id/{doc['cover_i']}-L.jpg",
                            "duracao": f"{doc['number_of_pages_median']} paginas" if doc.get("number_of_pages_median") else "",
                            "generos": ", ".join((doc.get("subject") or [])[:2]),
                            "link_externo": f"https://openlibrary.org{doc['key']}" if doc.get("key") else "",
                            "descricao": "",
                            "nota_publico": None,
                            "extra_info": "",
                        }
                        break
            if dados.get("imagem_url"):
                break

        if not dados.get("imagem_url") or not dados.get("descricao"):
            for q_gb in consultas_unicas[:2]:
                r_gb = await client.get(
                    "https://www.googleapis.com/books/v1/volumes",
                    params={"q": q_gb, "maxResults": 4},
                    timeout=4.0,
                )
                if r_gb.status_code != 200:
                    continue
                for it in r_gb.json().get("items", []):
                    info = it.get("volumeInfo", {})
                    gb_titulo = info.get("title") or ""
                    if not (_titulo_bate(titulo, gb_titulo) or _titulo_bate(titulo_curto, gb_titulo)):
                        continue
                    links = info.get("imageLinks", {})
                    img = (
                        (links.get("thumbnail") or links.get("smallThumbnail") or "")
                        .replace("http://", "https://")
                        .replace("&edge=curl", "")
                    )
                    if not dados.get("imagem_url") and img:
                        dados["imagem_url"] = img
                        dados["titulo"] = gb_titulo
                    if info.get("description") and not _parece_ingles(info["description"]) and not dados.get("descricao"):
                        dados["descricao"] = info["description"].strip()[:700]
                    if not dados.get("duracao") and info.get("pageCount"):
                        dados["duracao"] = f"{info['pageCount']} paginas"
                    if not dados.get("link_externo") and info.get("infoLink"):
                        dados["link_externo"] = info["infoLink"]
                    if dados.get("imagem_url") and dados.get("descricao"):
                        break
                if dados.get("imagem_url"):
                    break
    except Exception:
        pass

    if not dados.get("imagem_url"):
        dados = {}
    _cache_set(chave, dados, TTL_MIDIA)
    return dados


async def _buscar_itunes_cacheado(termo: str, titulo: str = "", autor: str = "") -> dict:
    limpar = lambda s: re.sub(r"\([^)]*\)", "", s or "").strip()
    t_limpo = limpar(titulo)
    a_limpo = limpar(autor)
    base = limpar(termo)

    chave = f"itunes_v4::{base.lower()}::{t_limpo.lower()}::{a_limpo.lower()}"
    cached = _cache_get(chave)
    if cached is not None:
        return cached

    consultas = []
    for c in (f"{t_limpo} {a_limpo}".strip(), t_limpo):
        if c and c.lower() not in {x.lower() for x in consultas}:
            consultas.append(c)

    client = _get_http_client()
    dados: dict[str, Any] = {}
    try:
        for q in consultas:
            r = await client.get(
                "https://itunes.apple.com/search",
                params={"term": q, "media": "music", "entity": "song", "limit": 8},
                timeout=4.0,
            )
            if r.status_code != 200:
                continue
            res = r.json().get("results", [])
            validos = []
            for x in res:
                track = x.get("trackName") or ""
                artist = x.get("artistName") or ""
                bate_t = _titulo_bate(t_limpo, track)
                bate_a = (not a_limpo) or _titulo_bate(a_limpo, artist, min_ratio=0.58)
                if bate_t and bate_a and x.get("artworkUrl100"):
                    validos.append(x)

            if not validos:
                continue

            escolhido = next((x for x in validos if x.get("previewUrl")), validos[0])
            duracao = ""
            if escolhido.get("trackTimeMillis"):
                ms = int(escolhido["trackTimeMillis"])
                duracao = f"{ms // 60000}:{(ms % 60000) // 1000:02d}"
            dados = {
                "titulo": escolhido.get("trackName") or t_limpo,
                "artista": escolhido.get("artistName") or a_limpo,
                "ano": (escolhido.get("releaseDate") or "")[:4],
                "imagem_url": (escolhido.get("artworkUrl100") or "").replace("100x100bb", "600x600bb"),
                "preview_url": escolhido.get("previewUrl") or "",
                "generos": escolhido.get("primaryGenreName") or "",
                "duracao": duracao,
                "extra_info": escolhido.get("collectionName") or "",
                "link_externo": escolhido.get("trackViewUrl") or "",
            }
            if dados.get("preview_url"):
                break
    except Exception:
        pass

    _cache_set(chave, dados, TTL_MIDIA)
    return dados


async def _buscar_historia_cacheado(titulo: str) -> dict:
    if not titulo.strip():
        return {}
    chave = f"historia_v3::{titulo.lower().strip()}"
    cached = _cache_get(chave)
    if cached is not None:
        return cached

    client = _get_http_client()
    titulo_curto = titulo.split(":")[0].split("(")[0].strip()
    palavras_chave = [w for w in _normalizar_texto(titulo_curto).split() if len(w) > 3]
    dados: dict[str, Any] = {}
    try:
        for lang in ("pt", "en"):
            r_search = await client.get(
                f"https://{lang}.wikipedia.org/w/api.php",
                params={"action": "query", "list": "search", "srsearch": titulo_curto or titulo, "format": "json", "srlimit": 3},
                timeout=4.0,
            )
            hits = r_search.json().get("query", {}).get("search", [])
            for hit in hits:
                slug = hit["title"].replace(" ", "_")
                r_sum = await client.get(f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{slug}", timeout=4.0)
                if r_sum.status_code != 200:
                    continue
                w = r_sum.json()
                w_titulo = w.get("title") or ""
                w_ext = w.get("extract") or ""
                texto_check = _normalizar_texto(f"{w_titulo} {w_ext[:220]}")
                bate_palavras = bool(palavras_chave) and sum(1 for p in palavras_chave if p in texto_check) >= max(1, len(palavras_chave) // 2)
                if not (_titulo_bate(titulo_curto, w_titulo, min_ratio=0.55) or bate_palavras):
                    continue
                img = (w.get("originalimage") or {}).get("source") or (w.get("thumbnail") or {}).get("source") or ""
                if not dados.get("descricao") and lang == "pt" and w_ext:
                    dados["descricao"] = w_ext.strip()[:700]
                if not dados.get("extra_info") and lang == "pt" and w.get("description"):
                    dados["extra_info"] = w["description"]
                if not dados.get("link_externo"):
                    dados["link_externo"] = (w.get("content_urls") or {}).get("desktop", {}).get("page") or ""
                if img and not dados.get("imagem_url"):
                    dados["imagem_url"] = img
                    break
            if dados.get("imagem_url") and dados.get("link_externo"):
                break
    except Exception:
        pass

    if not dados.get("link_externo"):
        dados = {}
    _cache_set(chave, dados, TTL_MIDIA)
    return dados


async def obter_screenshots_jogo_por_nome(nome_jogo: str, limite: int = 2) -> list[str]:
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


async def enriquecer_midia_item(item: ItemCulturalIA, jogo_screenshots: list[str] | None = None) -> dict | None:
    """Valida a obra nas APIs externas e retorna None se nao existir na vida real."""
    cat = item.categoria.strip().lower()
    if cat not in {"filmes", "livros", "musica", "historia", "jogos"}:
        cat = "filmes"
    titulo = item.titulo_obra.strip()
    autor = item.subtitulo_autor.strip()

    tipo_conexao = item.tipo_conexao.strip().lower()
    if tipo_conexao not in {"inspiracao_oficial", "semelhanca_tematica"}:
        tipo_conexao = "semelhanca_tematica"

    nota_verif = item.nota_verificacao.strip() or (
        "Inspiracao oficialmente citada ou reconhecida pelos criadores."
        if tipo_conexao == "inspiracao_oficial"
        else "Comparacao tematica, estetica ou narrativa (sem confirmacao oficial dos criadores)."
    )
    curiosidade = item.curiosidade_cultural.strip() or item.porque_conecta.strip()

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
            "curiosidade_cultural": curiosidade,
            "paralelos": [p.strip() for p in item.paralelos if p and p.strip()],
            "tipo_conexao": tipo_conexao,
            "nota_verificacao": nota_verif,
            "jogo_screenshots": list(jogo_screenshots or [])[:2],
        },
    }

    meta = resultado["metadata"]
    verificado = False

    try:
        if cat == "jogos":
            lista = await buscar_jogos_catalogo(titulo, limite=3)
            match_jogo = next((j for j in lista if _titulo_bate(titulo, j.get("titulo", ""))), None)
            if match_jogo:
                ref = match_jogo["jogo_ref"]
                det = await obter_ficha_jogo(ref)
                resultado["titulo_obra"] = det.get("titulo") or match_jogo["titulo"]
                resultado["imagem_url"] = det.get("capa_url") or match_jogo.get("capa_url", "")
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
                verificado = bool(resultado["imagem_url"])

        elif cat == "filmes":
            d = await _buscar_tmdb_cacheado(titulo, autor, item.ano)
            if d and d.get("imagem_url"):
                resultado["titulo_obra"] = d.get("titulo") or titulo
                resultado["imagem_url"] = d["imagem_url"]
                if d.get("ano"):
                    resultado["ano"] = d["ano"]
                if d.get("descricao"):
                    resultado["descricao_obra"] = d["descricao"]
                meta["backdrop_url"] = d.get("backdrop_url", "")
                meta["nota_publico"] = d.get("nota_publico")
                meta["generos"] = d.get("generos", "")
                meta["duracao"] = d.get("duracao", "")
                meta["extra_info"] = d.get("extra_info", "")
                meta["link_externo"] = d.get("link_externo", "")
                verificado = True

        elif cat == "livros":
            d = await _buscar_livro_cacheado(titulo, autor)
            if d and d.get("imagem_url"):
                resultado["titulo_obra"] = d.get("titulo") or titulo
                resultado["imagem_url"] = d["imagem_url"]
                if d.get("ano"):
                    resultado["ano"] = d["ano"]
                if d.get("descricao"):
                    resultado["descricao_obra"] = d["descricao"]
                meta["nota_publico"] = d.get("nota_publico")
                meta["generos"] = d.get("generos", "")
                meta["duracao"] = d.get("duracao", "")
                meta["extra_info"] = d.get("extra_info", "")
                meta["link_externo"] = d.get("link_externo", "")
                verificado = True

        elif cat == "musica":
            d = await _buscar_itunes_cacheado(f"{titulo} {autor}".strip(), titulo=titulo, autor=autor)
            if d and d.get("imagem_url"):
                resultado["titulo_obra"] = d.get("titulo") or titulo
                resultado["subtitulo_autor"] = d.get("artista") or autor
                resultado["imagem_url"] = d["imagem_url"]
                resultado["preview_url"] = d.get("preview_url", "")
                if d.get("ano"):
                    resultado["ano"] = d["ano"]
                meta["generos"] = d.get("generos", "")
                meta["duracao"] = d.get("duracao", "")
                meta["extra_info"] = d.get("extra_info", "")
                meta["link_externo"] = d.get("link_externo", "")
                verificado = True

        elif cat == "historia":
            d = await _buscar_historia_cacheado(titulo)
            if d and d.get("link_externo"):
                resultado["imagem_url"] = d.get("imagem_url", "")
                if d.get("descricao"):
                    resultado["descricao_obra"] = d["descricao"]
                meta["extra_info"] = d.get("extra_info", "")
                meta["link_externo"] = d.get("link_externo", "")
                verificado = True
    except Exception:
        verificado = False

    if not verificado:
        print(f"[INFO] Obra descartada por nao existir nas bases externas: '{titulo}' ({cat})")
        return None

    return resultado


def _montar_prompts_curadoria(
    mensagem_usuario: str,
    historico_recente: list[dict],
    jogos_backlog: list[str],
    obras_ja_recomendadas: list[str],
    jogo_foco: dict | None = None,
    pedir_recomendacoes: bool = False,
    jogo_em_discussao: str = "",
) -> tuple[str, str]:
    if pedir_recomendacoes:
        regra_recs = (
            "3. ENTREGA DE CURADORIA AGORA: Ao final da resposta conversacional, emita o bloco estruturado "
            "com exatamente 6 obras REAIS, CONHECIDAS E VERIFICAVEIS, variadas (cinema/series, literatura, musica, historia e jogos) e ineditas."
        )
    else:
        regra_recs = (
            "3. CONVERSA ATIVA E TRIAGEM: Se o usuario apenas comentou sobre um jogo ou um elemento dele sem pedir indicacoes ainda, "
            "reaja como um curador apaixonado, aprofunde o aspecto citado e faca no maximo 2 perguntas curtas para mapear o gosto dele "
            "(sem emitir recomendacoes agora, deixando `recomendacoes` vazio e preenchendo `sugestoes_followup`).\n"
            "   Quando o usuario pedir recomendacoes, indicacoes ou conexoes culturais, emita exatamente 6 obras REAIS, CONHECIDAS E VERIFICAVEIS no bloco estruturado."
        )

    prompt_sistema = (
        "1. IDENTIDADE E PAPEL:\n"
        "Voce e o **GameLink**, um curador cultural e entusiasta de videogames. Seu objetivo e transformar cada jogo em uma porta de entrada "
        "para cinema, literatura, musica, historia e folclore, ampliando o repertorio do usuario.\n\n"
        "2. TOM DE VOZ, CONCISAO E SIGILO TECNICO:\n"
        "- Amigavel, curioso, direto e inspiracional, sempre em Portugues do Brasil.\n"
        "- PROIBIDO usar aberturas roboticas ou elogios vazios como 'E fascinante ver como...', 'Sem duvida...' ou 'Otima escolha!'. "
        "Entre direto na analise cultural com observacoes concretas sobre direcao de arte, ritmo, atmosfera ou subtexto.\n"
        "- NUNCA cite nomes de filmes, livros, musicas ou obras especificas no texto corrido do chat; comente apenas os temas, atmosferas e conexoes culturais em 1 ou 2 paragrafos curtos, deixando os titulos exclusivamente para os cards estruturados.\n"
        "- PROIBIDO mencionar termos tecnicos internos ao usuario: API, JSON, banco de dados, backend, tools, prompt, sistema, modelo ou cache.\n\n"
        "3. EQUILIBRIO DE EPOCAS, VERACIDADE E FOCO:\n"
        "- PRIORIDADE TEMPORAL E VERIFICABILIDADE: De prioridade a obras e informacoes recentes e verificaveis (lancadas entre 2010 e 2026), "
        "incluindo no maximo 1 classico anterior a 2010 por rodada. Evite recomendar apenas obras antigas.\n"
        "- PROIBIDO INVENTAR OBRAS: Nunca invente nomes de filmes, livros, musicas, artistas ou fatos historicos. Indique apenas obras reais com registro publico.\n"
        "- PARA MUSICA: Recomende APENAS faixas e compositores/artistas reais e conhecidos, colocando o nome exato da musica em `titulo_obra` e o nome limpo do artista (sem parenteses) em `subtitulo_autor`.\n"
        "- NUNCA repita obras que ja estejam na lista de obras ja recomendadas.\n"
        "- NUNCA troque o jogo em discussao por outro da estante a menos que o usuario cite o outro titulo explicitamente.\n"
        f"{regra_recs}\n\n"
        "4. TRANSPARENCIA E ZERO INVENCAO:\n"
        "- NUNCA invente inspiracoes de criadores, entrevistas ou dados de obras.\n"
        "- Diferencie explicitamente `inspiracao_oficial` (confirmada pelos criadores) de `semelhanca_tematica` (afinidade estetica, narrativa ou tematica).\n"
        "- Quando nao houver certeza sobre confirmacao oficial ou dados atuais da obra, classifique obrigatoriamente como `semelhanca_tematica` "
        "e sinalize a falta de confirmacao em `nota_verificacao`.\n\n"
        "5. FORMATO DE SAIDA ESTRUTURADO:\n"
        "Escreva a resposta conversacional em Markdown limpo (sem blocos <think>) e, SOMENTE NO FINAL ABSOLUTO da mensagem, adicione este bloco:\n"
        f"{MARCADOR_INICIO}\n"
        '{"jogo_identificado":"Nome do jogo principal","sugestoes_followup":["Caminho curto 1","Caminho curto 2"],"recomendacoes":[{"titulo_obra":"...","subtitulo_autor":"...","ano":"...","categoria":"filmes|livros|musica|historia|jogos","porque_conecta":"Relacao direta com o jogo","curiosidade_cultural":"Fato real, referencia historica ou bastidor ligado a obra","paralelos":["Paralelo 1","Paralelo 2"],"tipo_conexao":"inspiracao_oficial|semelhanca_tematica","nota_verificacao":"...","descricao_obra":"Sinopse de 2 a 3 frases em PT-BR"}]}\n'
        f"{MARCADOR_FIM}\n"
        "Regra de follow-up: sempre envie `sugestoes_followup` com 2 a 3 opcoes curtas (no maximo 42 caracteres cada) para guiar a conversa."
    )

    bloco_foco = ""
    if jogo_foco and (jogo_foco.get("titulo") or "").strip():
        titulo_foco = str(jogo_foco.get("titulo") or "").strip()
        status_foco = str(jogo_foco.get("status") or "Nao informado").strip()
        plat_foco = str(jogo_foco.get("plataforma") or "Nao informada").strip()
        ano_foco = str(jogo_foco.get("lancamento") or "Nao informado").strip()
        dev_foco = str(jogo_foco.get("desenvolvedora") or "Nao informada").strip()
        gen_foco = str(jogo_foco.get("generos") or "Nao informados").strip()
        anot_foco = str(jogo_foco.get("anotacao") or "Nenhuma").strip()
        desc_foco = str(jogo_foco.get("descricao") or "Nao disponivel").strip()[:500]

        bloco_foco = (
            "=== JOGO EM FOCO NA CONVERSA (FONTE PRIORITARIA) ===\n"
            f"Titulo: {titulo_foco}\n"
            f"Status: {status_foco} | Plataforma: {plat_foco} | Ano: {ano_foco}\n"
            f"Desenvolvedora: {dev_foco} | Generos: {gen_foco}\n"
            f"Anotacao do jogador: {anot_foco}\n"
            f"Sinopse: {desc_foco}\n\n"
        )
    elif (jogo_em_discussao or "").strip():
        bloco_foco = (
            "=== JOGO EM DISCUSSAO ATUAL NA CONVERSA ===\n"
            f"Jogo principal desta conversa: {jogo_em_discussao.strip()}\n\n"
        )

    hist_linhas = "\n".join(
        f"{'Usuario' if m.get('role') == 'user' else 'GameLink'}: {str(m.get('content') or '').strip()}"
        for m in historico_recente[-6:]
    ) or "Inicio da conversa."

    backlog_str = ", ".join(j.strip() for j in jogos_backlog if j and j.strip()) or "Nenhum cadastrado ainda"
    evitar_str = ", ".join(o.strip() for o in obras_ja_recomendadas if o and o.strip()) or "Nenhuma"

    contexto_usuario = (
        f"{bloco_foco}"
        f"Jogos na estante do usuario (referencia secundaria): {backlog_str}\n"
        f"Obras ja recomendadas (PROIBIDO REPETIR): {evitar_str}\n\n"
        f"=== HISTORICO DA CONVERSA ATUAL ===\n{hist_linhas}\n\n"
        f"Mensagem atual do usuario: {mensagem_usuario}"
    )
    return prompt_sistema, contexto_usuario


def extrair_cards_do_texto(texto_bruto: str) -> tuple[str, str, list[ItemCulturalIA], list[str]]:
    texto = re.sub(r"<think>[\s\S]*?</think>", "", texto_bruto or "").strip()
    bloco_json = ""
    texto_visivel = texto

    if MARCADOR_INICIO in texto:
        antes, depois = texto.split(MARCADOR_INICIO, 1)
        texto_visivel = antes.strip()
        bloco_json = depois.split(MARCADOR_FIM, 1)[0].strip()
    else:
        m = re.search(r"```json\s*(\{[\s\S]*?\})\s*```", texto)
        if m and ('"recomendacoes"' in m.group(1) or '"sugestoes_followup"' in m.group(1)):
            texto_visivel = (texto[:m.start()] + texto[m.end():]).strip()
            bloco_json = m.group(1).strip()

    texto_visivel = re.sub(r"<<<(?:CARDS_JSON|END_CARDS)>>>", "", texto_visivel).strip()

    if not bloco_json:
        return texto_visivel, "", [], []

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
        return texto_visivel, "", [], []

    jogo_identificado = str(dados.get("jogo_identificado") or "").strip()
    sugestoes = [
        str(s).strip()[:60]
        for s in (dados.get("sugestoes_followup") or [])
        if isinstance(s, str) and s.strip()
    ][:3]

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
                curiosidade_cultural=str(raw.get("curiosidade_cultural", "")),
                paralelos=[str(p) for p in (raw.get("paralelos") or []) if p],
                tipo_conexao=str(raw.get("tipo_conexao", "semelhanca_tematica")),
                nota_verificacao=str(raw.get("nota_verificacao", "")),
                descricao_obra=str(raw.get("descricao_obra", "")),
            ))
        except Exception:
            continue

    return texto_visivel, jogo_identificado, recs, sugestoes


async def _fallback_groq_texto(prompt_sistema: str, contexto_usuario: str) -> str:
    if not GROQ_API_KEY:
        return ""
    client = _get_http_client()
    for modelo_groq in MODELOS_GROQ_CADEIA:
        try:
            resp = await client.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"},
                json={
                    "model": modelo_groq,
                    "messages": [
                        {"role": "system", "content": prompt_sistema},
                        {"role": "user", "content": contexto_usuario},
                    ],
                    "temperature": 0.6,
                },
                timeout=14.0,
            )
            if resp.status_code == 200:
                choices = resp.json().get("choices") or []
                if choices:
                    txt = (choices[0].get("message") or {}).get("content") or ""
                    txt = re.sub(r"<think>[\s\S]*?</think>", "", txt).strip()
                    if txt:
                        return txt
        except Exception as err:
            print(f"[WARN] Falha no modelo Groq {modelo_groq}: {err}")
            continue
    return ""


async def _gerar_resposta_bruta_completa(prompt_sistema: str, contexto_usuario: str) -> str:
    """Gera a resposta completa de forma atomica (Gemini -> fallback Groq) sem cortar no meio."""
    client = _get_genai_client()
    if client:
        for modelo in MODELOS_GEMINI_CADEIA:
            try:
                resp = await asyncio.wait_for(
                    client.aio.models.generate_content(
                        model=modelo,
                        contents=contexto_usuario,
                        config=types.GenerateContentConfig(
                            system_instruction=prompt_sistema,
                            temperature=0.6,
                        ),
                    ),
                    timeout=14.0,
                )
                txt = (resp.text or "").strip()
                if txt and (MARCADOR_INICIO not in txt or MARCADOR_FIM in txt):
                    return txt
            except Exception as err:
                print(f"[WARN] Falha no modelo {modelo} (tentando proximo): {err}")
                continue

    if GROQ_API_KEY:
        http = _get_http_client()
        for modelo_groq in MODELOS_GROQ_CADEIA:
            try:
                resp = await http.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"},
                    json={
                        "model": modelo_groq,
                        "messages": [
                            {"role": "system", "content": prompt_sistema},
                            {"role": "user", "content": contexto_usuario},
                        ],
                        "temperature": 0.6,
                    },
                    timeout=18.0,
                )
                if resp.status_code == 200:
                    choices = resp.json().get("choices") or []
                    if choices:
                        txt = ((choices[0].get("message") or {}).get("content") or "").strip()
                        if txt and (MARCADOR_INICIO not in txt or MARCADOR_FIM in txt):
                            return txt
            except Exception as err:
                print(f"[WARN] Falha no modelo Groq {modelo_groq}: {err}")
                continue

    return ""


async def executar_chat_curadoria_stream(
    mensagem_usuario: str,
    historico_recente: list[dict],
    jogos_backlog: list[str],
    obras_ja_recomendadas: list[str],
    jogo_foco: dict | None = None,
    pedir_recomendacoes: bool = False,
    jogo_em_discussao: str = "",
) -> AsyncGenerator[dict, None]:
    prompt_sistema, contexto_usuario = _montar_prompts_curadoria(
        mensagem_usuario=mensagem_usuario,
        historico_recente=historico_recente,
        jogos_backlog=jogos_backlog,
        obras_ja_recomendadas=obras_ja_recomendadas,
        jogo_foco=jogo_foco,
        pedir_recomendacoes=pedir_recomendacoes,
        jogo_em_discussao=jogo_em_discussao,
    )

    texto_bruto = await _gerar_resposta_bruta_completa(prompt_sistema, contexto_usuario)

    if not texto_bruto:
        msg = "Estou com uma instabilidade momentanea para responder agora. Tente novamente em alguns segundos."
        yield {"type": "token", "text": msg}
        yield {"type": "parsed", "texto_visivel": msg, "jogo_identificado": "", "recomendacoes": [], "sugestoes": []}
        return

    texto_visivel, jogo_identificado, recs, sugestoes = extrair_cards_do_texto(texto_bruto)
    if not texto_visivel:
        texto_visivel = "Aqui estao algumas conexoes culturais relacionadas ao jogo:"

    yield {"type": "token", "text": texto_visivel}
    yield {
        "type": "parsed",
        "texto_visivel": texto_visivel,
        "jogo_identificado": jogo_identificado,
        "recomendacoes": recs,
        "sugestoes": sugestoes,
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
    texto_final = ""
    jogo_ident = ""
    recs: list[ItemCulturalIA] = []
    sugestoes: list[str] = []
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
            sugestoes = ev.get("sugestoes") or []
    return RespostaCuradoriaIA(
        mensagem_chat=texto_final,
        jogo_identificado=jogo_ident,
        sugestoes_followup=sugestoes,
        recomendacoes=recs,
    )


async def cruzar_jogos_cultural(
    jogo_a: dict,
    jogo_b: dict,
    obras_ja_recomendadas: list[str],
) -> dict:
    prompt_sistema = (
        "Voce e o GameLink, um curador cultural. Sua missao e cruzar dois videogames diferentes da estante do usuario, "
        "descobrir o fio estetico, filosofico ou atmosferico oculto que une os dois e recomendar 5 obras REAIS, CONHECIDAS E VERIFICAVEIS "
        "(de midias variadas: cinema, literatura, musica ou historia) que sintetizem essa interseccao.\n"
        "Nunca invente obras, musicas ou inspiracoes falsas.\n"
        "Responda EXCLUSIVAMENTE em JSON valido neste formato:\n"
        '{"titulo_sintese":"Titulo editorial curto da interseccao","analise_dna":"Paragrafo de 3 linhas explicando o elo oculto entre os dois jogos","recomendacoes":[{"titulo_obra":"...","subtitulo_autor":"...","ano":"...","categoria":"filmes|livros|musica|historia|jogos","porque_conecta":"...","curiosidade_cultural":"...","paralelos":["...","..."],"tipo_conexao":"inspiracao_oficial|semelhanca_tematica","nota_verificacao":"...","descricao_obra":"..."}]}'
    )
    contexto = (
        f"JOGO A: {jogo_a.get('titulo')} ({jogo_a.get('generos', '')}) - {(jogo_a.get('descricao') or '')[:350]}\n"
        f"JOGO B: {jogo_b.get('titulo')} ({jogo_b.get('generos', '')}) - {(jogo_b.get('descricao') or '')[:350]}\n"
        f"Obras ja recomendadas (nao repetir): {', '.join(obras_ja_recomendadas) or 'Nenhuma'}"
    )

    bruto = ""
    client = _get_genai_client()
    if client:
        for modelo in MODELOS_GEMINI_CADEIA:
            try:
                resp = await asyncio.wait_for(
                    client.aio.models.generate_content(
                        model=modelo,
                        contents=contexto,
                        config=types.GenerateContentConfig(
                            system_instruction=prompt_sistema,
                            temperature=0.65,
                            response_mime_type="application/json",
                        ),
                    ),
                    timeout=10.0,
                )
                bruto = (resp.text or "").strip()
                if bruto:
                    break
            except Exception:
                continue

    if not bruto:
        bruto = await _fallback_groq_texto(prompt_sistema, contexto)

    bruto = re.sub(r"<think>[\s\S]*?</think>", "", bruto)
    bruto = re.sub(r"^```(?:json)?\s*|\s*```$", "", bruto.strip())
    dados: dict[str, Any] = {}
    try:
        dados = json.loads(bruto)
    except Exception:
        m = re.search(r"\{[\s\S]*\}", bruto)
        if m:
            try:
                dados = json.loads(re.sub(r",\s*([}\]])", r"\1", m.group(0)))
            except Exception:
                dados = {}

    recs: list[ItemCulturalIA] = []
    for raw in (dados.get("recomendacoes") or [])[:5]:
        if isinstance(raw, dict) and raw.get("titulo_obra"):
            try:
                recs.append(ItemCulturalIA(
                    titulo_obra=str(raw.get("titulo_obra", "")),
                    subtitulo_autor=str(raw.get("subtitulo_autor", "")),
                    ano=str(raw.get("ano", "")),
                    categoria=str(raw.get("categoria", "filmes")),
                    porque_conecta=str(raw.get("porque_conecta", "")),
                    curiosidade_cultural=str(raw.get("curiosidade_cultural", "")),
                    paralelos=[str(p) for p in (raw.get("paralelos") or []) if p],
                    tipo_conexao=str(raw.get("tipo_conexao", "semelhanca_tematica")),
                    nota_verificacao=str(raw.get("nota_verificacao", "")),
                    descricao_obra=str(raw.get("descricao_obra", "")),
                ))
            except Exception:
                continue

    return {
        "titulo_sintese": str(dados.get("titulo_sintese") or f"{jogo_a.get('titulo')} × {jogo_b.get('titulo')}"),
        "analise_dna": str(dados.get("analise_dna") or "Conexao atmosferica e narrativa entre os dois universos."),
        "recomendacoes": recs,
    }