<a id="readme-top"></a>

<!-- SHIELDS DO PROJETO -->
<div align="center">

[![Contributors][contributors-shield]][contributors-url]
[![Forks][forks-shield]][forks-url]
[![Stargazers][stars-shield]][stars-url]
[![Issues][issues-shield]][issues-url]
[![License][license-shield]][license-url]

</div>

<!-- CABEÇALHO / LOGO -->
<br />
<div align="center">
  <h3 align="center">GameLink</h3>

  <p align="center">
    <em>Todo jogo abre outro mundo.</em>
    <br />
    Plataforma de gestão pessoal de jogos e curadoria cultural intermidiática com Inteligência Artificial Generativa.
    <br />
    <br />
    <a href="https://github.com/alessandrober25/GameLink"><strong>Explorar o repositório »</strong></a>
    <br />
    <br />
    <a href="https://github.com/alessandrober25/GameLink">Ver Demo (Render)</a>
    &middot;
    <a href="https://github.com/alessandrober25/GameLink/issues/new?labels=bug">Reportar Bug</a>
    &middot;
    <a href="https://github.com/alessandrober25/GameLink/issues/new?labels=enhancement">Sugerir Melhoria</a>
  </p>
</div>

<!-- SUMÁRIO -->
<details>
  <summary>Sumário</summary>
  <ol>
    <li>
      <a href="#sobre-o-projeto">Sobre o Projeto</a>
      <ul>
        <li><a href="#tecnologias-utilizadas">Tecnologias Utilizadas</a></li>
      </ul>
    </li>
    <li><a href="#arquitetura-e-fluxo">Arquitetura e Fluxo</a></li>
    <li>
      <a href="#como-executar-localmente">Como Executar Localmente</a>
      <ul>
        <li><a href="#pré-requisitos">Pré-requisitos</a></li>
        <li><a href="#instalação">Instalação</a></li>
      </ul>
    </li>
    <li><a href="#funcionalidades">Funcionalidades</a></li>
    <li><a href="#deploy-neon--render">Deploy (Neon + Render)</a></li>
    <li><a href="#roadmap">Roadmap</a></li>
    <li><a href="#contribuição">Contribuição</a></li>
    <li><a href="#licença">Licença</a></li>
    <li><a href="#contato">Contato</a></li>
  </ol>
</details>

---

## Sobre o Projeto

O **GameLink** é uma aplicação web que combina uma **estante pessoal de jogos (*backlog*)** com um **curador cultural baseado em IA Generativa**. Em vez de recomendar apenas jogos semelhantes, o sistema utiliza cada jogo da biblioteca do usuário — somado às suas anotações e percepções sobre atmosfera, narrativa e trilha sonora — como ponto de partida para descobrir obras conectadas em outras mídias: **cinema, literatura, música, fatos históricos e outros jogos**.

O projeto foi concebido com uma arquitetura enxuta e direta, composta por três núcleos principais (`api.py`, `core/servicos.py` e `static/index.html`), utilizando **prompting estruturado**, **streaming em tempo real (SSE)** e **enriquecimento dinâmico via APIs externas de mídia**, sem necessidade de pipelines complexos de RAG ou bancos vetoriais.

### Principais diferenciais:
* **Estante Editorial:** Controle de status (`Jogando`, `Já joguei`, `Pretendo jogar`), avaliação (1 a 10), tempo jogado, anotações pessoais e enriquecimento automático de sinopse e capturas de tela.
* **Curadoria Intermidiática em Streaming:** Conversas contextualizadas por jogo ou livres, com respostas transmitidas palavra por palavra via *Server-Sent Events* (SSE) e geração de cards interativos.
* **Rigor Cultural:** Distinção explícita entre **inspiração oficial confirmada** pelos criadores e **semelhança temática/estética**.
* **Cruzamento de DNA Cultural:** Síntese gerada por IA a partir da interseção filosófica, narrativa e estética entre dois jogos da estante do usuário.

<p align="right">(<a href="#readme-top">voltar ao topo</a>)</p>

### Tecnologias Utilizadas

* [![Python][Python.org]][Python-url]
* [![FastAPI][FastAPI.tiangolo]][FastAPI-url]
* [![PostgreSQL][PostgreSQL.org]][PostgreSQL-url]
* [![HTML5][HTML5-badge]][HTML5-url]
* [![CSS3][CSS3-badge]][CSS3-url]
* [![JavaScript][JS-badge]][JS-url]

* **Banco de Dados em Nuvem:** PostgreSQL serverless hospedado no **Neon** (`psycopg` + `psycopg_pool`).
* **Hospedagem:** Deploy contínuo preparado para o **Render**.
* **Design System Editorial:** Tipografia híbrida (`Newsreader` + `Inter`) e paleta dark museológica (`#100E15` / `#FF6598`).

<p align="right">(<a href="#readme-top">voltar ao topo</a>)</p>

---

## Arquitetura e Fluxo

A estrutura do repositório mantém toda a lógica concentrada em poucos arquivos bem delimitados:

```text
GameLink/
├── api.py                  # Servidor FastAPI, autenticação, rotas REST, SSE e persistência no Neon
├── core/
│   └── servicos.py         # Orquestração da IA Generativa, busca em catálogos e enriquecimento de mídia
├── static/
│   └── index.html          # Interface Single-Page (HTML5 + Design System CSS + JavaScript Vanilla)
├── requirements.txt        # Dependências Python do projeto
└── README.md               # Documentação do projeto
```

1. **`static/index.html`**: Consome `/api/estado` para hidratar a estante, as conversas e o feed cultural do usuário autenticado, além de abrir conexões de leitura contínua com `/api/chat/stream`.
2. **`api.py`**: Gerencia o pool de conexões com o PostgreSQL (Neon), valida usuários, atualiza automaticamente o status de jogos detectados na conversa e persiste mensagens e recomendações.
3. **`core/servicos.py`**: Executa as chamadas ao modelo de IA em modo streaming, estrutura as recomendações por categoria e consulta APIs externas para anexar capas, sinopses e prévias de áudio/vídeo.

<p align="right">(<a href="#readme-top">voltar ao topo</a>)</p>

---

## Como Executar Localmente

Siga os passos abaixo para rodar o GameLink na sua máquina.

### Pré-requisitos

* Python 3.10 ou superior
* Uma instância PostgreSQL no [Neon](https://neon.tech/) (ou banco PostgreSQL compatível)
* Chaves de API configuradas para o provedor de IA e catálogos utilizados em `core/servicos.py`

### Instalação

1. Clone o repositório:
   ```sh
   git clone https://github.com/alessandrober25/GameLink.git
   cd GameLink
   ```

2. Crie e ative um ambiente virtual:
   ```sh
   python -m venv venv
   # Windows:
   venv\Scripts\activate
   # Linux/macOS:
   source venv/bin/activate
   ```

3. Instale as dependências:
   ```sh
   pip install -r requirements.txt
   ```

4. Crie um arquivo `.env` na raiz do projeto com a string de conexão do Neon e suas chaves de API:
   ```env
   DATABASE_URL=postgresql://usuario:senha@ep-seu-endpoint.neon.tech/neondb?sslmode=require
   # Adicione também as variáveis de ambiente exigidas em core/servicos.py (ex: GEMINI_API_KEY, RAWG_API_KEY, etc.)
   ```

5. Inicie o servidor FastAPI:
   ```sh
   uvicorn api:app --reload
   ```

6. Acesse `http://127.0.0.1:8000` no navegador.

<p align="right">(<a href="#readme-top">voltar ao topo</a>)</p>

---

## Funcionalidades

- [x] **Autenticação e Modo Visitante:** Cadastro, login com hash SHA-256 e acesso direto como visitante.
- [x] **Minha Estante:** Banner de destaque, métricas em tempo real (total, jogando, já joguei, pretendo jogar e média das notas), busca e ordenação.
- [x] **Ficha Editorial + Chat Contextual:** Edição inline de status, tempo jogado, avaliação e anotações pessoais lado a lado com o chat dedicado ao jogo.
- [x] **Detecção Automática de Progresso:** Atualização automática do status do jogo na estante quando o usuário relata ter iniciado ou zerado um título no chat.
- [x] **Chat Curador Global:** Histórico de conversas salvas, seletor de jogo em foco e atalhos para recomendações e obras lado cult.
- [x] **Feed de Recomendados e Favoritos:** Agrupamento por jogo de origem, filtros por linguagem artística (`Filmes`, `Livros`, `Música`, `História`, `Jogos`), modal detalhado de conexões e lista de favoritos.
- [x] **Cruzar DNA:** Síntese cultural entre dois jogos escolhidos da estante.

<p align="right">(<a href="#readme-top">voltar ao topo</a>)</p>

---

## Deploy (Neon + Render)

O projeto está preparado para hospedagem em nuvem utilizando **Neon** (banco de dados) e **Render** (Web Service):

1. **Banco de Dados (Neon):**
   * Crie um projeto no [Neon](https://neon.tech/) e copie a *Connection String* (`postgresql://...`).
   * As tabelas (`usuarios`, `backlog_jogos`, `discovery_feed`, `chat_conversas`, `chat_mensagens`) são criadas automaticamente na inicialização do `api.py` através da função `_garantir_tabelas()`.

2. **Aplicação Web (Render):**
   * Crie um novo **Web Service** no [Render](https://render.com/) conectado ao repositório `alessandrober25/GameLink`.
   * **Build Command:** `pip install -r requirements.txt`
   * **Start Command:** `uvicorn api:app --host 0.0.0.0 --port $PORT`
   * **Environment Variables:** Configure `DATABASE_URL` com a URL do Neon e as demais chaves de API utilizadas em `core/servicos.py`.

<p align="right">(<a href="#readme-top">voltar ao topo</a>)</p>

---

## Roadmap

- [ ] Exportação da estante e das conexões culturais em relatório editorial
- [ ] Compartilhamento público de fichas e cruzamentos de DNA via link
- [ ] Recomendações baseadas na análise global de todos os jogos avaliados com nota máxima

Veja as [issues abertas](https://github.com/alessandrober25/GameLink/issues) para acompanhar melhorias planejadas.

<p align="right">(<a href="#readme-top">voltar ao topo</a>)</p>

---

## Contribuição

Contribuições são muito bem-vindas! Se quiser propor melhorias:

1. Faça um Fork do projeto
2. Crie uma Branch para sua feature (`git checkout -b feature/NovaFeature`)
3. Faça o Commit das suas alterações (`git commit -m 'Adiciona NovaFeature'`)
4. Faça o Push para a Branch (`git push origin feature/NovaFeature`)
5. Abra um Pull Request

<p align="right">(<a href="#readme-top">voltar ao topo</a>)</p>

---

## Licença

Distribuído sob a licença MIT. Consulte o arquivo `LICENSE` para mais informações.

<p align="right">(<a href="#readme-top">voltar ao topo</a>)</p>

---

## Contato

**Alessandro** — [@alessandrober25](https://github.com/alessandrober25)

Link do Projeto: [https://github.com/alessandrober25/GameLink](https://github.com/alessandrober25/GameLink)

<p align="right">(<a href="#readme-top">voltar ao topo</a>)</p>

<!-- MARKDOWN LINKS & IMAGES -->
[contributors-shield]: https://img.shields.io/github/contributors/alessandrober25/GameLink.svg?style=for-the-badge
[contributors-url]: https://github.com/alessandrober25/GameLink/graphs/contributors
[forks-shield]: https://img.shields.io/github/forks/alessandrober25/GameLink.svg?style=for-the-badge
[forks-url]: https://github.com/alessandrober25/GameLink/network/members
[stars-shield]: https://img.shields.io/github/stars/alessandrober25/GameLink.svg?style=for-the-badge
[stars-url]: https://github.com/alessandrober25/GameLink/stargazers
[issues-shield]: https://img.shields.io/github/issues/alessandrober25/GameLink.svg?style=for-the-badge
[issues-url]: https://github.com/alessandrober25/GameLink/issues
[license-shield]: https://img.shields.io/github/license/alessandrober25/GameLink.svg?style=for-the-badge
[license-url]: https://github.com/alessandrober25/GameLink/blob/main/LICENSE

[Python.org]: https://img.shields.io/badge/Python-3776AB?style=for-the-badge&logo=python&logoColor=white
[Python-url]: https://www.python.org/
[FastAPI.tiangolo]: https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white
[FastAPI-url]: https://fastapi.tiangolo.com/
[PostgreSQL.org]: https://img.shields.io/badge/PostgreSQL_(Neon)-4169E1?style=for-the-badge&logo=postgresql&logoColor=white
[PostgreSQL-url]: https://neon.tech/
[HTML5-badge]: https://img.shields.io/badge/HTML5-E34F26?style=for-the-badge&logo=html5&logoColor=white
[HTML5-url]: https://developer.mozilla.org/pt-BR/docs/Web/HTML
[CSS3-badge]: https://img.shields.io/badge/CSS3-1572B6?style=for-the-badge&logo=css3&logoColor=white
[CSS3-url]: https://developer.mozilla.org/pt-BR/docs/Web/CSS
[JS-badge]: https://img.shields.io/badge/JavaScript-F7DF1E?style=for-the-badge&logo=javascript&logoColor=black
[JS-url]: https://developer.mozilla.org/pt-BR/docs/Web/JavaScript