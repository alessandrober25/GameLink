import asyncio
import os
import re
import httpx
from dotenv import load_dotenv
from google import genai
from google.genai import types
from langchain_core.tools import tool
from langchain_google_genai import ChatGoogleGenerativeAI

load_dotenv()

RAWG_API_KEY = os.getenv("RAWG_API_KEY", "").strip()
TMDB_API_KEY = os.getenv("TMDB_API_KEY", "").strip()
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY", "").strip()


def _parece_ingles(texto: str) -> bool:
    if not texto:
        return False
    palavras_en = re.findall(
        r"\b(the|and|with|from|your|into|world|game|players|their|which|where|story|about|when|after)\b",
        texto.lower(),
    )
    return len(palavras_en) >= 3


async def traduzir_para_ptbr(texto: str) -> str:
    """Traduz sinopses em inglês para Português do Brasil apenas quando estritamente necessário."""
    limpo = (texto or "").strip()
    if not limpo or not GOOGLE_API_KEY:
        return limpo
    try:
        llm = ChatGoogleGenerativeAI(model="gemini-3.5-flash-lite")
        resp = await llm.ainvoke(
            "Traduza o texto abaixo sobre um jogo ou obra cultural para Português do Brasil (PT-BR) de forma natural e clara. Retorne APENAS a tradução:\n\n"
            + limpo[:1400]
        )
        traduzido = getattr(resp, "text", None) or resp.content
        return str(traduzido).strip() or limpo
    except Exception:
        return limpo


async def buscar_lista_jogos_rawg(termo: str, limite: int = 6) -> list[dict]:
    """Busca rápida na Steam Store em PT-BR com fallback para RAWG (exclusivos de console)."""
    q = termo.strip()
    if len(q) < 2:
        return []

    resultados = []
    titulos_vistos = set()

    async with httpx.AsyncClient(timeout=6.0) as client:
        # 1. Busca ultrarrápida na Steam Store (BR / Português)
        try:
            r_steam = await client.get(
                "https://store.steampowered.com/api/storesearch/",
                params={"term": q, "l": "brazilian", "cc": "br"},
            )
            if r_steam.status_code == 200:
                for item in r_steam.json().get("items", [])[:limite]:
                    app_id = item.get("id")
                    nome = item.get("name", "")
                    if not app_id or not nome:
                        continue
                    titulos_vistos.add(nome.lower())
                    capa = f"https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{app_id}/header.jpg"
                    resultados.append({
                        "rawg_id": f"steam_{app_id}",
                        "titulo": nome,
                        "plataformas": "PC (Steam)",
                        "generos": "",
                        "lancamento": "",
                        "capa_url": capa,
                        "metacritic": (item.get("metascore") or None),
                    })
        except Exception:
            pass

        # 2. Completa com RAWG para exclusivos Nintendo / PlayStation / Xbox
        if len(resultados) < 3 and RAWG_API_KEY:
            try:
                r_rawg = await client.get(
                    "https://api.rawg.io/api/games",
                    params={"key": RAWG_API_KEY, "search": q, "page_size": limite},
                )
                if r_rawg.status_code == 200:
                    for j in r_rawg.json().get("results", []):
                        nome = j.get("name", "")
                        if nome.lower() in titulos_vistos:
                            continue
                        titulos_vistos.add(nome.lower())
                        plats = ", ".join(p["platform"]["name"] for p in (j.get("platforms") or [])[:3]) or "Console"
                        generos = ", ".join(g["name"] for g in (j.get("genres") or [])[:2])
                        resultados.append({
                            "rawg_id": f"rawg_{j.get('id')}",
                            "titulo": nome,
                            "plataformas": plats,
                            "generos": generos,
                            "lancamento": (j.get("released") or "")[:4],
                            "capa_url": j.get("background_image") or "",
                            "metacritic": j.get("metacritic"),
                        })
                        if len(resultados) >= limite:
                            break
            except Exception:
                pass

    return resultados[:limite]


async def obter_detalhes_jogo_por_id(jogo_ref: str | int) -> dict:
    """Busca ficha completa via Steam Store (já em PT-BR) ou fallback RAWG."""
    ref_str = str(jogo_ref).strip()
    if not ref_str:
        return {}

    if ref_str.startswith("steam_"):
        app_id = ref_str.replace("steam_", "")
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.get(
                "https://store.steampowered.com/api/appdetails",
                params={"appids": app_id, "l": "brazilian", "cc": "br"},
            )
            if r.status_code != 200:
                return {}
            bloco = r.json().get(app_id, {})
            if not bloco.get("success"):
                return {}

            d = bloco.get("data", {})
            sinopse_pt = re.sub(r"<[^>]+>", "", d.get("short_description") or "").strip()
            screenshots = [s.get("path_thumbnail") or s.get("path_full") for s in (d.get("screenshots") or [])[:4]]
            trailer_url = ""
            movies = d.get("movies") or []
            if movies:
                mp4 = movies[0].get("mp4") or {}
                webm = movies[0].get("webm") or {}
                trailer_url = mp4.get("480") or mp4.get("max") or webm.get("480") or webm.get("max") or ""

            generos = ", ".join(g.get("description", "") for g in (d.get("genres") or [])[:3])
            devs = ", ".join((d.get("developers") or [])[:2])
            pubs = ", ".join((d.get("publishers") or [])[:2])
            data_lanc = (d.get("release_date") or {}).get("date", "")
            ano = re.search(r"\d{4}", data_lanc)

            return {
                "rawg_id": int(app_id),
                "titulo": d.get("name", ""),
                "lancamento": ano.group(0) if ano else data_lanc,
                "metacritic": (d.get("metacritic") or {}).get("score"),
                "plataformas": "PC (Steam)",
                "capa_url": d.get("header_image") or "",
                "screenshots": screenshots,
                "trailer_url": trailer_url,
                "desenvolvedora": devs,
                "publicadora": pubs,
                "descricao": sinopse_pt,
                "generos": generos,
            }

    rawg_num = ref_str.replace("rawg_", "")
    if not RAWG_API_KEY or not rawg_num.isdigit():
        return {}

    async with httpx.AsyncClient(timeout=10.0) as client:
        req_det = client.get(f"https://api.rawg.io/api/games/{rawg_num}", params={"key": RAWG_API_KEY})
        req_shots = client.get(f"https://api.rawg.io/api/games/{rawg_num}/screenshots", params={"key": RAWG_API_KEY})
        req_movies = client.get(f"https://api.rawg.io/api/games/{rawg_num}/movies", params={"key": RAWG_API_KEY})

        res_det, res_shots, res_movies = await asyncio.gather(
            req_det, req_shots, req_movies, return_exceptions=True
        )
        if isinstance(res_det, Exception) or res_det.status_code != 200:
            return {}

        d = res_det.json()
        descricao_en = (d.get("description_raw") or "")[:900]
        descricao_pt = await traduzir_para_ptbr(descricao_en) if descricao_en else ""

        screenshots = []
        if not isinstance(res_shots, Exception) and res_shots.status_code == 200:
            screenshots = [s["image"] for s in res_shots.json().get("results", [])[:4]]

        trailer_url = ""
        if not isinstance(res_movies, Exception) and res_movies.status_code == 200:
            filmes = res_movies.json().get("results", [])
            if filmes:
                trailer_url = filmes[0].get("data", {}).get("480") or filmes[0].get("data", {}).get("max", "")

        return {
            "rawg_id": int(rawg_num),
            "titulo": d.get("name", ""),
            "lancamento": (d.get("released") or "")[:4],
            "metacritic": d.get("metacritic"),
            "plataformas": ", ".join(p["platform"]["name"] for p in (d.get("platforms") or [])[:4]) or "Console",
            "capa_url": d.get("background_image") or "",
            "screenshots": screenshots,
            "trailer_url": trailer_url,
            "desenvolvedora": ", ".join(dev["name"] for dev in d.get("developers", [])[:2]),
            "publicadora": ", ".join(p["name"] for p in d.get("publishers", [])[:2]),
            "descricao": descricao_pt,
            "generos": ", ".join(g["name"] for g in (d.get("genres") or [])[:3]),
        }


async def obter_detalhes_completos_rawg(titulo_jogo: str) -> dict:
    """Busca ficha completa de um jogo pelo nome (Steam PT-BR primeiro, RAWG como fallback)."""
    lista = await buscar_lista_jogos_rawg(titulo_jogo, limite=1)
    if lista and lista[0].get("rawg_id"):
        det = await obter_detalhes_jogo_por_id(lista[0]["rawg_id"])
        if det:
            return det
    return {"titulo": titulo_jogo}


async def _buscar_wikipedia_pt(termo: str) -> dict:
    """Busca resumo enciclopédico e imagem histórica real na Wikipédia em Português."""
    async with httpx.AsyncClient(
        timeout=7.0,
        headers={"User-Agent": "GameLinkCulturalApp/1.0 (contato@gamelink.local)"},
        follow_redirects=True,
    ) as client:
        r_search = await client.get(
            "https://pt.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": termo,
                "format": "json",
                "srlimit": 2,
            },
        )
        resultados = r_search.json().get("query", {}).get("search", [])
        if not resultados:
            return {}

        titulo_artigo = resultados[0]["title"].replace(" ", "_")
        r_sum = await client.get(f"https://pt.wikipedia.org/api/rest_v1/page/summary/{titulo_artigo}")
        if r_sum.status_code != 200:
            return {}

        dados = r_sum.json()
        img = (dados.get("originalimage") or {}).get("source") or (dados.get("thumbnail") or {}).get("source") or ""
        resumo = (dados.get("extract") or "").strip()
        return {"imagem_url": img, "descricao_obra": resumo}


async def _buscar_google_books_pt(titulo: str) -> dict:
    """Busca capa oficial e sinopse em português na Google Books API."""
    async with httpx.AsyncClient(timeout=7.0) as client:
        r = await client.get(
            "https://www.googleapis.com/books/v1/volumes",
            params={"q": titulo, "langRestrict": "pt", "maxResults": 3},
        )
        if r.status_code != 200:
            return {}
        itens = r.json().get("items", [])
        for it in itens:
            info = it.get("volumeInfo", {})
            links = info.get("imageLinks", {})
            img = links.get("thumbnail") or links.get("smallThumbnail") or ""
            if img.startswith("http://"):
                img = img.replace("http://", "https://")
            img = img.replace("&edge=curl", "")
            desc = (info.get("description") or "").strip()
            if img or desc:
                return {"imagem_url": img, "descricao_obra": desc}
        return {}


async def buscar_midia_completa_obra(titulo: str, categoria: str, descricao_fallback: str = "") -> dict:
    """Busca capa oficial, trailer ou prévia de áudio para os títulos encontrados pelo curador."""
    cat = categoria.strip().lower()
    if cat == "jogos":
        det = await obter_detalhes_completos_rawg(titulo)
        return {
            "imagem_url": det.get("capa_url", ""),
            "descricao_obra": det.get("descricao") or descricao_fallback,
            "screenshots": det.get("screenshots", []),
            "video_url": det.get("trailer_url", ""),
            "preview_url": "",
        }

    async with httpx.AsyncClient(timeout=8.0) as client:
        try:
            if cat == "historia":
                wiki = await _buscar_wikipedia_pt(titulo)
                return {
                    "imagem_url": wiki.get("imagem_url", ""),
                    "descricao_obra": wiki.get("descricao_obra") or descricao_fallback,
                    "screenshots": [],
                    "video_url": "",
                    "preview_url": "",
                }

            elif cat == "livros":
                gbook = await _buscar_google_books_pt(titulo)
                if gbook.get("imagem_url") or gbook.get("descricao_obra"):
                    return {
                        "imagem_url": gbook.get("imagem_url", ""),
                        "descricao_obra": gbook.get("descricao_obra") or descricao_fallback,
                        "screenshots": [],
                        "video_url": "",
                        "preview_url": "",
                    }

                r = await client.get(
                    "https://openlibrary.org/search.json",
                    params={
                        "q": titulo,
                        "limit": 4,
                        "fields": "title,author_name,first_publish_year,cover_i",
                    },
                )
                docs = r.json().get("docs", [])
                for d in sorted(docs, key=lambda x: 0 if x.get("cover_i") else 1):
                    if d.get("cover_i"):
                        img = f"https://covers.openlibrary.org/b/id/{d['cover_i']}-L.jpg"
                        autores = ", ".join((d.get("author_name") or [])[:2])
                        ano_pub = d.get("first_publish_year") or ""
                        desc_ol = descricao_fallback or (f"Obra literária de {autores}" + (f" ({ano_pub})." if ano_pub else "."))
                        return {
                            "imagem_url": img,
                            "descricao_obra": desc_ol,
                            "screenshots": [],
                            "video_url": "",
                            "preview_url": "",
                        }

            elif cat == "filmes" and TMDB_API_KEY:
                r = await client.get(
                    "https://api.themoviedb.org/3/search/movie",
                    params={"api_key": TMDB_API_KEY, "query": titulo, "language": "pt-BR", "page": 1},
                )
                res = r.json().get("results", [])
                if res:
                    f = res[0]
                    poster = f.get("backdrop_path") or f.get("poster_path")
                    img = f"https://image.tmdb.org/t/p/w780{poster}" if poster else ""
                    sinopse = (f.get("overview") or "").strip() or descricao_fallback
                    return {
                        "imagem_url": img,
                        "descricao_obra": sinopse,
                        "screenshots": [],
                        "video_url": "",
                        "preview_url": "",
                    }

            elif cat == "musica":
                r = await client.get(
                    "https://itunes.apple.com/search",
                    params={"term": titulo, "media": "music", "limit": 1},
                )
                res = r.json().get("results", [])
                if res:
                    m = res[0]
                    art = (m.get("artworkUrl100") or "").replace("100x100bb", "600x600bb")
                    ano_faixa = (m.get("releaseDate") or "")[:4]
                    desc = descricao_fallback or (
                        f"Faixa de {m.get('artistName', '')} no álbum '{m.get('collectionName', '')}'"
                        + (f" ({ano_faixa})." if ano_faixa else ".")
                    )
                    return {
                        "imagem_url": art,
                        "descricao_obra": desc,
                        "screenshots": [],
                        "video_url": "",
                        "preview_url": m.get("previewUrl") or "",
                    }
        except Exception:
            pass

    return {
        "imagem_url": "",
        "descricao_obra": descricao_fallback,
        "screenshots": [],
        "video_url": "",
        "preview_url": "",
    }


@tool
async def pesquisar_universo_cultural(
    jogo_referencia: str,
    interesses_e_temas: str,
    obras_ja_recomendadas: str = "",
) -> str:
    """
    Pesquisa no Google conexões culturais reais, profundas e não genéricas (filmes, livros,
    músicas/compositores, contextos históricos e jogos similares) ligadas ao jogo e aos interesses do jogador.
    """
    if not GOOGLE_API_KEY:
        return "Chave de pesquisa não configurada."

    client = genai.Client(api_key=GOOGLE_API_KEY)
    prompt = f"""
    Pesquise no Google referências culturais reais, específicas e aclamadas conectadas ao jogo "{jogo_referencia}".
    Foco e interesses do jogador: {interesses_e_temas}.
    Obras que JÁ foram recomendadas e DEVEM ser evitadas: {obras_ja_recomendadas or 'Nenhuma'}.

    Evite clichês genéricos. Traga sugestões específicas e bem fundamentadas cobrindo:
    - 1 a 2 Filmes ou séries (informe título oficial, diretor e ano)
    - 1 a 2 Livros (informe título oficial, autor e ano)
    - 1 a 2 Músicas, faixas ou álbuns de trilha sonora (informe nome exato da faixa/álbum e artista/compositor)
    - 1 Contexto, evento ou período histórico real (use o nome enciclopédico exato do tema histórico)
    - 1 a 2 Jogos com proposta narrativa, estética ou mecânica próxima

    Para cada item, escreva também um resumo objetivo de 2 frases em Português do Brasil.
    """

    for modelo in ("gemini-3.5-flash-lite", "gemini-2.5-flash"):
        try:
            response = await client.aio.models.generate_content(
                model=modelo,
                contents=prompt,
                config=types.GenerateContentConfig(
                    tools=[types.Tool(google_search=types.GoogleSearch())],
                ),
            )
            texto = (response.text or "").strip()
            if texto:
                return texto
        except Exception:
            continue

    return "Não foi possível consultar a pesquisa web neste momento; utilize seu conhecimento curatorial evitando duplicatas."