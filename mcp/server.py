"""Aegis MCP Server — expõe operações de ticketing para Claude Code."""
from __future__ import annotations

import asyncio
import mimetypes
import os
import tempfile
import textwrap
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import jsonschema
from mcp import types
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server

BASE_URL = os.environ.get("AEGIS_BASE_URL", "http://localhost:8000").rstrip("/")
API_KEY: str | None = os.environ.get("AEGIS_API_KEY")  # preferido: chave pessoal, não expira
# Allowed values for create_ticket's "project" (tag names already registered in Aegis),
# comma-separated. Unset: any tag name is accepted.
PROJECT_TAGS: list[str] = [
    tag.strip() for tag in os.environ.get("AEGIS_MCP_PROJECT_TAGS", "").split(",") if tag.strip()
]
TOKEN: str | None = None  # fallback (AEGIS_TOKEN ou login), preenchido no startup
_MY_USER_ID: int | None = None  # cache de GET /auth/me, resolvido sob demanda (mine=true)


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

def _auth_header() -> dict[str, str]:
    if API_KEY:
        return {"X-Aegis-Key": API_KEY}
    return {"Authorization": f"Bearer {TOKEN}"}


def _headers() -> dict[str, str]:
    return {**_auth_header(), "Content-Type": "application/json"}


async def _get(path: str, params: dict | None = None) -> Any:
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.get(f"{BASE_URL}/v1{path}", headers=_headers(), params=params)
        r.raise_for_status()
        return r.json()


async def _post(path: str, body: dict) -> Any:
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(f"{BASE_URL}/v1{path}", headers=_headers(), json=body)
        r.raise_for_status()
        return r.json()


async def _patch(path: str, body: dict) -> Any:
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.patch(f"{BASE_URL}/v1{path}", headers=_headers(), json=body)
        r.raise_for_status()
        return r.json()


async def _post_file(path: str, file_path: Path, data: dict) -> Any:
    """Multipart upload — sem Content-Type manual, o httpx gera o boundary."""
    content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    async with httpx.AsyncClient(timeout=120) as client:
        r = await client.post(
            f"{BASE_URL}/v1{path}",
            headers=_auth_header(),
            data=data,
            files={"file": (file_path.name, file_path.read_bytes(), content_type)},
        )
        r.raise_for_status()
        return r.json()


async def _put(path: str, body: dict) -> Any:
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.put(f"{BASE_URL}/v1{path}", headers=_headers(), json=body)
        r.raise_for_status()
        return r.json()


async def _delete(path: str) -> None:
    """DELETE responde 204 sem corpo — nada a desserializar."""
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.delete(f"{BASE_URL}/v1{path}", headers=_headers())
        r.raise_for_status()


# ---------------------------------------------------------------------------
# Auth: AEGIS_API_KEY (recomendado) > AEGIS_TOKEN (JWT, expira) > login com senha
# ---------------------------------------------------------------------------
#
# AEGIS_API_KEY é o caminho recomendado: gere em POST /v1/auth/api-key (ou pela
# UI, se disponível) e nunca expira até ser rotacionada/revogada. Não requer
# guardar a senha da conta em lugar nenhum. AEGIS_TOKEN e AEGIS_EMAIL+
# AEGIS_PASSWORD seguem funcionando como fallback para compatibilidade.

async def _my_user_id() -> int:
    """Resolve e cacheia o id do usuário autenticado (pra filtro mine=true)."""
    global _MY_USER_ID
    if _MY_USER_ID is None:
        me = await _get("/auth/me")
        _MY_USER_ID = me["id"]
    return _MY_USER_ID


async def _tag_ids_by_name(names: list[str]) -> tuple[list[int], list[str]]:
    """Tag names (case-insensitive) → ids, plus the names that matched no tag."""
    by_name = {tag["name"].casefold(): tag["id"] for tag in await _get("/tags")}
    ids = [by_name[name.casefold()] for name in names if name.casefold() in by_name]
    unknown = [name for name in names if name.casefold() not in by_name]
    return ids, unknown


async def _resolve_token() -> str:
    env_token = os.environ.get("AEGIS_TOKEN")
    if env_token:
        return env_token

    email = os.environ.get("AEGIS_EMAIL")
    password = os.environ.get("AEGIS_PASSWORD")
    if not email or not password:
        raise RuntimeError(
            "Configure AEGIS_API_KEY (recomendado), AEGIS_TOKEN, ou "
            "(AEGIS_EMAIL + AEGIS_PASSWORD) nas variáveis de ambiente."
        )

    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(
            f"{BASE_URL}/v1/auth/login",
            json={"email": email, "password": password},
        )
        r.raise_for_status()
        return r.json()["access_token"]


# ---------------------------------------------------------------------------
# Formatters — transforma respostas da API em texto legível para o LLM
# ---------------------------------------------------------------------------

def _fmt_ticket(t: dict) -> str:
    assigned = t.get("assigned_to") or {}
    tags = ", ".join(tag["name"] for tag in t.get("tags", [])) or "—"
    sla = t.get("sla_due_at") or "—"
    text = textwrap.dedent(f"""\
        ID: {t['id']}  |  Ref: {t['external_id']}
        Assunto: {t['subject']}
        Status: {t['status']}  |  Prioridade: {t.get('priority') or '—'}  |  Tipo: {t.get('type') or '—'}
        Cliente (source): {t.get('source_name', '—')}
        Responsável: {assigned.get('name', 'não atribuído')}
        Tags: {tags}
        SLA vence em: {sla}
    """).strip()
    if t.get("first_response_at") or t.get("first_response_due_at"):
        text += (
            f"\nPrimeira resposta: {t.get('first_response_at') or 'ainda não'}"
            f"  |  meta: {t.get('first_response_due_at') or '—'}"
        )
    if t.get("stalled_since"):
        text += f"\nParado desde: {t['stalled_since']}"
    return text


_MATCH_FIELD_LABELS = {
    "description": "descrição",
    "message": "mensagem",
    "internal_note": "nota interna",
}


def _fmt_search_match(match: dict | None) -> str:
    """Where a search term was found, when not in the subject: '«term»' marks the match."""
    if not match or match["field"] not in _MATCH_FIELD_LABELS or not match["snippet"]:
        return ""
    excerpt = "".join(
        f"«{segment['text']}»" if segment["match"] else segment["text"]
        for segment in match["snippet"]
    )
    return f"\nEncontrado em ({_MATCH_FIELD_LABELS[match['field']]}): {excerpt.strip()}"


def _fmt_message(m: dict) -> str:
    direction = "↑ Equipe" if m["direction"] == "outbound" else "↓ Cliente"
    internal = " [nota interna]" if m.get("is_internal") else ""
    anexos = "".join(f"\n  📎 {_fmt_attachment(a)}" for a in m.get("attachments") or [])
    return f"[{m['created_at'][:19]}] {direction} — {m['author_name']}{internal}\n{m['body']}{anexos}"


def _fmt_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def _fmt_attachment(a: dict) -> str:
    # GET /tickets/{id}/attachments devolve original_filename; o embed em mensagens devolve filename
    nome = a.get("original_filename") or a.get("filename")
    interno = " [interno]" if a.get("is_internal") else ""
    return f"#{a['id']}  {nome}  ({a['content_type']}, {_fmt_size(a['size_bytes'])}){interno}"


def _fmt_checklist(items: list[dict]) -> str:
    if not items:
        return "(sem itens)"
    done = sum(1 for i in items if i.get("is_done"))
    lines = [f"Progresso: {done}/{len(items)}"]
    for i in items:
        lines.append(f"  [{'x' if i.get('is_done') else ' '}] #{i['id']}  {i['text']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Checklist — leitura e resolução de item
# ---------------------------------------------------------------------------
#
# Não existe GET dedicado: GET /v1/tickets/{id} já devolve checklist_items[]
# (id, text, is_done, position) e checklist_progress.


async def _fetch_checklist(ticket_id: int) -> list[dict]:
    ticket = await _get(f"/tickets/{ticket_id}")
    return sorted(ticket.get("checklist_items", []), key=lambda i: i["position"])


def _resolve_checklist_item(items: list[dict], item_id: int | None, item_text: str | None) -> dict:
    """Localiza um item por id ou por texto.

    Casamento por texto: exato primeiro, substring como fallback. Ambiguidade nunca
    é resolvida por chute — marcar o item errado é silencioso, e um erro que lista
    os candidatos com id custa só uma mensagem a mais.
    """
    if item_id is None and not item_text:
        raise ValueError("Informe item_id ou item_text.")

    disponiveis = _fmt_checklist(items)

    if item_id is not None:
        match = next((i for i in items if i["id"] == item_id), None)
        if match is None:
            raise ValueError(f"Item #{item_id} não existe nesta checklist.\n{disponiveis}")
        return match

    alvo = item_text.strip().casefold()  # type: ignore[union-attr]
    exatos = [i for i in items if i["text"].strip().casefold() == alvo]
    candidatos = exatos or [i for i in items if alvo in i["text"].casefold()]

    if not candidatos:
        raise ValueError(f"Nenhum item casa com '{item_text}'.\n{disponiveis}")
    if len(candidatos) > 1:
        lista = "\n".join(f"  #{i['id']}  {i['text']}" for i in candidatos)
        raise ValueError(
            f"'{item_text}' casa com {len(candidatos)} itens — repita usando item_id:\n{lista}"
        )
    return candidatos[0]


# ---------------------------------------------------------------------------
# MCP Server
# ---------------------------------------------------------------------------

def _tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="list_tickets",
            description=(
                "Lista tickets do Aegis com filtros opcionais. "
                "Use para ver tickets abertos, atribuídos a alguém, por status, prioridade, tag "
                "(ex: os tickets de um projeto) ou busca textual. "
                "Pra ver só a sua fila (o caso mais comum), use mine=true — evita puxar chamados de "
                "colegas por padrão. Use assigned_to_user_id quando precisar olhar o ticket de um "
                "colega pra dar uma mão. Combine limit+offset pra paginar além do primeiro lote."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "status": {
                        "type": "string",
                        "description": "Filtrar por status: open, in_progress, resolved, closed",
                    },
                    "priority": {
                        "type": "string",
                        "description": "Filtrar por prioridade: low, medium, high, urgent",
                    },
                    "search": {
                        "type": "string",
                        "description": (
                            "Busca no assunto, descrição e mensagens (inclusive notas internas), "
                            "sem diferenciar acento e tolerando erro de digitação no assunto. "
                            "Resultados por relevância. Um termo com cara de referência "
                            "(SUP-2026-0012, AEGIS-…, 'AEGIS-') busca só na referência; um número "
                            "também casa o ID do ticket. Uma palavra como 'aegis' NÃO casa a "
                            "referência AEGIS-…: para os tickets de um projeto, use tags."
                        ),
                    },
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Nomes de tag (ex: ['Aegis']): traz os tickets com QUALQUER uma delas. "
                            "Sem diferenciar maiúsculas. Use list_tags para ver os nomes."
                        ),
                    },
                    "active_only": {
                        "type": "boolean",
                        "description": "Se true, retorna apenas tickets abertos/em andamento (default: false)",
                    },
                    "unassigned": {
                        "type": "boolean",
                        "description": "Se true, retorna apenas tickets sem responsável",
                    },
                    "stalled": {
                        "type": "boolean",
                        "description": (
                            "Se true, só os tickets parados: a escalação já avisou e nada mudou "
                            "desde então (o mesmo do resumo semanal), do parado há mais tempo ao "
                            "mais recente. Os outros filtros são ignorados."
                        ),
                    },
                    "mine": {
                        "type": "boolean",
                        "description": (
                            "Se true, retorna só os tickets atribuídos a você (resolve seu próprio "
                            "usuário via /auth/me). Atalho pra não precisar saber seu próprio ID."
                        ),
                    },
                    "assigned_to_user_id": {
                        "type": "integer",
                        "description": (
                            "Filtrar por um responsável específico (ID numérico do usuário) — "
                            "pra ver os tickets de um colega. Ignorado se mine=true."
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Quantidade máxima de resultados (default: 20, max: 100)",
                        "default": 20,
                    },
                    "offset": {
                        "type": "integer",
                        "description": "Pula os N primeiros resultados — pra paginar além do primeiro lote (default: 0)",
                        "default": 0,
                    },
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="get_ticket",
            description=(
                "Retorna os detalhes completos de um ticket, incluindo as últimas mensagens "
                "da conversa e notas internas."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "ticket_id": {
                        "type": "integer",
                        "description": "ID numérico do ticket (ex: 42)",
                    },
                    "messages_limit": {
                        "type": "integer",
                        "description": "Quantas mensagens recentes incluir (default: 10)",
                        "default": 10,
                    },
                },
                "required": ["ticket_id"],
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="add_note",
            description="Adiciona uma nota interna a um ticket (visível apenas para a equipe).",
            input_schema={
                "type": "object",
                "properties": {
                    "ticket_id": {"type": "integer", "description": "ID do ticket"},
                    "body": {"type": "string", "description": "Conteúdo da nota"},
                },
                "required": ["ticket_id", "body"],
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="list_attachments",
            description=(
                "Lista os anexos de um ticket (id, nome, tipo, tamanho), marcando os "
                "internos (visíveis só para a equipe) com [interno]."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "ticket_id": {"type": "integer", "description": "ID do ticket"},
                },
                "required": ["ticket_id"],
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="download_attachment",
            description=(
                "Baixa um anexo para o disco local e devolve o caminho do arquivo — depois "
                "é possível abrir com Read (imagens, PDFs e texto são legíveis). Use "
                "list_attachments para descobrir o attachment_id."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "attachment_id": {"type": "integer", "description": "ID do anexo"},
                    "save_dir": {
                        "type": "string",
                        "description": (
                            "Diretório de destino (default: pasta temporária do sistema, "
                            "subpasta aegis-attachments)"
                        ),
                    },
                },
                "required": ["attachment_id"],
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="upload_attachment",
            description=(
                "Anexa um arquivo local a um ticket. Por padrão o anexo é INTERNO (visível "
                "só para a equipe); passe is_internal=false só se o anexo não for sensível. "
                "Tipos aceitos: imagens, PDF, txt/csv, Word/Excel, vídeo e HTML, até 10 MB."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "ticket_id": {"type": "integer", "description": "ID do ticket"},
                    "file_path": {
                        "type": "string",
                        "description": "Caminho absoluto do arquivo local a enviar",
                    },
                    "is_internal": {
                        "type": "boolean",
                        "description": "Se true (default), o anexo é visível só para a equipe",
                        "default": True,
                    },
                },
                "required": ["ticket_id", "file_path"],
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="update_status",
            description="Altera o status de um ticket.",
            input_schema={
                "type": "object",
                "properties": {
                    "ticket_id": {"type": "integer", "description": "ID do ticket"},
                    "status": {
                        "type": "string",
                        "enum": ["open", "in_progress", "resolved", "closed"],
                        "description": "Novo status do ticket",
                    },
                },
                "required": ["ticket_id", "status"],
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="create_ticket",
            description="Cria um ticket interno no Aegis (equivalente a 'Reportar Problema').",
            input_schema={
                "type": "object",
                "properties": {
                    "subject": {"type": "string", "description": "Resumo do problema"},
                    "description": {"type": "string", "description": "Descrição detalhada"},
                    "type": {
                        "type": "string",
                        "enum": ["bug", "improvement", "suggestion"],
                        "description": "Tipo do ticket (default: bug)",
                        "default": "bug",
                    },
                    "priority": {
                        "type": "string",
                        "enum": ["low", "medium", "high", "urgent"],
                        "description": "Prioridade (default: medium)",
                        "default": "medium",
                    },
                    "assign_to_me": {
                        "type": "boolean",
                        "description": "Se true, atribui o ticket ao usuário autenticado no MCP (default: false)",
                        "default": False,
                    },
                    "project": {
                        "type": "string",
                        **({"enum": PROJECT_TAGS} if PROJECT_TAGS else {}),
                        "description": (
                            "Projeto ao qual a tarefa pertence — anexa a tag correspondente "
                            "(já cadastrada no Aegis com a mesma cor usada no Google Calendar). "
                            "Usado pelo weekly-report pra agrupar o relatório por projeto."
                        ),
                    },
                    "checklist_items": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Subtarefas a criar já na abertura do ticket, na ordem informada. "
                            "Use para quebrar um trabalho grande (onboarding de projeto novo, "
                            "desenho de módulo) em itens marcáveis numa única chamada."
                        ),
                    },
                },
                "required": ["subject", "description"],
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="list_checklist",
            description=(
                "Lista os itens da checklist de progresso de um ticket, com o id de cada "
                "item e o progresso (concluídos/total)."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "ticket_id": {"type": "integer", "description": "ID do ticket"},
                },
                "required": ["ticket_id"],
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="add_checklist_items",
            description=(
                "Adiciona um ou mais itens à checklist de um ticket, na ordem informada. "
                "Os itens são acrescentados ao final da lista existente."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "ticket_id": {"type": "integer", "description": "ID do ticket"},
                    "items": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                        "description": "Textos dos itens, na ordem em que devem aparecer",
                    },
                },
                "required": ["ticket_id", "items"],
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="update_checklist_item",
            description=(
                "Marca/desmarca um item da checklist como concluído e/ou altera o texto dele. "
                "Identifique o item por item_id (preciso) ou por item_text (casa texto exato e, "
                "se não achar, substring). Informe ao menos um de text/is_done."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "ticket_id": {"type": "integer", "description": "ID do ticket"},
                    "item_id": {
                        "type": "integer",
                        "description": "ID do item (use list_checklist para descobrir)",
                    },
                    "item_text": {
                        "type": "string",
                        "description": (
                            "Alternativa ao item_id: texto do item. Se casar com mais de um, "
                            "a chamada falha listando os candidatos — nenhum item é alterado."
                        ),
                    },
                    "is_done": {
                        "type": "boolean",
                        "description": "true marca como concluído, false desmarca",
                    },
                    "text": {"type": "string", "description": "Novo texto do item"},
                },
                "required": ["ticket_id"],
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="delete_checklist_item",
            description=(
                "Remove um item da checklist de um ticket. Identifique por item_id ou "
                "item_text (mesma regra de casamento do update_checklist_item)."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "ticket_id": {"type": "integer", "description": "ID do ticket"},
                    "item_id": {"type": "integer", "description": "ID do item"},
                    "item_text": {
                        "type": "string",
                        "description": "Alternativa ao item_id: texto do item",
                    },
                },
                "required": ["ticket_id"],
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="list_tags",
            description="Lista as tags cadastradas no Aegis (nome, cor, descrição).",
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        ),
        types.Tool(
            name="set_tag_color",
            description=(
                "Cria ou atualiza a cor de uma tag (ex: um novo projeto). "
                "Requer conta admin no Aegis."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Nome exato da tag"},
                    "color": {
                        "type": "string",
                        "description": "Cor em hex (ex: #46d6db). Se a tag não existir, é criada.",
                    },
                    "description": {"type": "string", "description": "Descrição opcional"},
                },
                "required": ["name", "color"],
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="update_tags",
            description=(
                "Substitui as tags de um ticket já existente. Recebe NOMES de tag "
                "(os ids são resolvidos internamente). ATENÇÃO: substitui o conjunto "
                "inteiro — tags que não estiverem na lista são removidas do ticket. "
                "Passe uma lista vazia para remover todas."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "ticket_id": {"type": "integer", "description": "ID do ticket"},
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Nomes exatos das tags que o ticket deve ter ao final. "
                            "Use list_tags para ver os nomes disponíveis."
                        ),
                    },
                },
                "required": ["ticket_id", "tags"],
                "additionalProperties": False,
            },
        ),
    ]


TOOLS: list[types.Tool] = _tools()
_INPUT_SCHEMAS: dict[str, dict[str, Any]] = {tool.name: tool.input_schema for tool in TOOLS}


def _text_result(text: str, *, is_error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=is_error)


async def _list_tools(
    ctx: ServerRequestContext, params: types.PaginatedRequestParams | None
) -> types.ListToolsResult:
    return types.ListToolsResult(tools=TOOLS)


async def _call_tool(
    ctx: ServerRequestContext, params: types.CallToolRequestParams
) -> types.CallToolResult:
    arguments = params.arguments or {}
    schema = _INPUT_SCHEMAS.get(params.name)
    if schema is not None:
        # SDK 1.x validated the arguments against the tool's inputSchema; 2.x leaves it to the server.
        try:
            jsonschema.validate(instance=arguments, schema=schema)
        except jsonschema.ValidationError as exc:
            return _text_result(f"Input validation error: {exc.message}", is_error=True)

    try:
        result = await _dispatch(params.name, arguments)
    except httpx.HTTPStatusError as exc:
        result = f"Erro HTTP {exc.response.status_code}: {exc.response.text[:300]}"
    except Exception as exc:
        result = f"Erro: {exc}"

    return _text_result(result)


server = Server("aegis", on_list_tools=_list_tools, on_call_tool=_call_tool)


async def _dispatch(name: str, args: dict) -> str:
    if name == "list_tickets":
        params: dict = {}
        if args.get("stalled"):
            params["stalled"] = True
            args = {key: args[key] for key in ("limit", "offset") if key in args}
        for key in ("status", "priority", "search", "active_only", "unassigned"):
            if args.get(key) is not None:
                params[key] = args[key]
        if args.get("search"):
            params["sort"] = "relevance"
        if args.get("tags"):
            tag_ids, unknown = await _tag_ids_by_name(args["tags"])
            if unknown:
                known = ", ".join(sorted(t["name"] for t in await _get("/tags")))
                return f"Tag(s) não encontrada(s): {', '.join(unknown)}. Tags existentes: {known}."
            params["tag_ids"] = tag_ids
        if args.get("mine"):
            params["assigned_to_user_id"] = await _my_user_id()
        elif args.get("assigned_to_user_id") is not None:
            params["assigned_to_user_id"] = args["assigned_to_user_id"]
        params["limit"] = min(int(args.get("limit", 20)), 100)
        params["offset"] = max(int(args.get("offset", 0)), 0)

        data = await _get("/tickets", params=params)
        items = data.get("items", [])
        total = data.get("total", 0)

        if not items:
            return "Nenhum ticket encontrado com os filtros informados."

        shown_from = params["offset"] + 1
        shown_to = params["offset"] + len(items)
        lines = [f"Encontrados {total} ticket(s). Exibindo {shown_from}–{shown_to}"
                 + (f" (use offset={shown_to} pra ver os próximos)" if shown_to < total else "")
                 + ":\n"]
        for t in items:
            lines.append(_fmt_ticket(t) + _fmt_search_match(t.get("search_match")))
            lines.append("")
        return "\n".join(lines).strip()

    if name == "get_ticket":
        ticket_id = int(args["ticket_id"])
        msg_limit = int(args.get("messages_limit", 10))

        ticket, all_messages, attachments = await asyncio.gather(
            _get(f"/tickets/{ticket_id}"),
            _get(f"/tickets/{ticket_id}/messages"),
            _get(f"/tickets/{ticket_id}/attachments"),
        )

        public_msgs = [m for m in all_messages if not m.get("is_internal")]
        internal_msgs = [m for m in all_messages if m.get("is_internal")]

        lines = ["=== TICKET ===", _fmt_ticket(ticket), ""]

        if ticket.get("description"):
            lines += ["=== DESCRIÇÃO ===", ticket["description"], ""]

        checklist = sorted(ticket.get("checklist_items", []), key=lambda i: i["position"])
        if checklist:
            lines += ["=== CHECKLIST ===", _fmt_checklist(checklist), ""]

        if attachments:
            lines.append("=== ANEXOS ===")
            lines += [_fmt_attachment(a) for a in attachments]
            lines.append("")

        recent_public = public_msgs[-msg_limit:] if len(public_msgs) > msg_limit else public_msgs
        if recent_public:
            lines.append(f"=== CONVERSA (últimas {len(recent_public)} mensagens) ===")
            for m in recent_public:
                lines.append(_fmt_message(m))
                lines.append("")

        if internal_msgs:
            lines.append("=== NOTAS INTERNAS ===")
            for m in internal_msgs:
                lines.append(_fmt_message(m))
                lines.append("")

        return "\n".join(lines).strip()

    if name == "add_note":
        ticket_id = int(args["ticket_id"])
        note = await _post(f"/tickets/{ticket_id}/notes", {"body": args["body"]})
        return f"Nota adicionada ao ticket #{ticket_id} (ID da nota: {note['id']})."

    if name == "list_attachments":
        ticket_id = int(args["ticket_id"])
        attachments = await _get(f"/tickets/{ticket_id}/attachments")
        if not attachments:
            return f"Ticket #{ticket_id} não tem anexos."
        lista = "\n".join(_fmt_attachment(a) for a in attachments)
        return f"Anexos do ticket #{ticket_id}:\n{lista}"

    if name == "download_attachment":
        attachment_id = int(args["attachment_id"])
        async with httpx.AsyncClient(timeout=120) as client:
            r = await client.get(
                f"{BASE_URL}/v1/attachments/{attachment_id}/download", headers=_auth_header()
            )
            r.raise_for_status()
        if not r.content:
            return (
                f"Download do anexo #{attachment_id} veio vazio — em ambiente sem "
                "mod_xsendfile (dev local) o corpo não é servido."
            )
        # O nome original só viaja no Content-Disposition (filename*=UTF-8''<url-encoded>)
        disposition = r.headers.get("content-disposition", "")
        _, _, encoded_name = disposition.partition("filename*=UTF-8''")
        filename = Path(unquote(encoded_name)).name or f"attachment-{attachment_id}"
        default_dir = Path(tempfile.gettempdir()) / "aegis-attachments"
        target_dir = Path(args.get("save_dir") or default_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{attachment_id}-{filename}"
        target.write_bytes(r.content)
        return f"Anexo #{attachment_id} salvo em: {target}  ({_fmt_size(len(r.content))})"

    if name == "upload_attachment":
        ticket_id = int(args["ticket_id"])
        file_path = Path(args["file_path"]).expanduser()
        if not file_path.is_file():
            return f"Arquivo não encontrado: {file_path}"
        is_internal = bool(args.get("is_internal", True))
        att = await _post_file(
            f"/tickets/{ticket_id}/attachments",
            file_path,
            {"is_internal": str(is_internal).lower()},
        )
        return f"Anexo enviado ao ticket #{ticket_id}: {_fmt_attachment(att)}"

    if name == "update_status":
        ticket_id = int(args["ticket_id"])
        new_status = args["status"]
        ticket = await _patch(f"/tickets/{ticket_id}/status", {"status": new_status})
        return f"Ticket #{ticket_id} atualizado: status = {ticket['status']}."

    if name == "create_ticket":
        import httpx as _httpx
        form = {
            "subject": args["subject"],
            "description": args["description"],
            "type": args.get("type", "bug"),
            "priority": args.get("priority", "medium"),
            "assign_to_me": str(args.get("assign_to_me", False)).lower(),
        }
        if args.get("project"):
            form["project"] = args["project"]
        async with _httpx.AsyncClient(timeout=30) as client:
            r = await client.post(
                f"{BASE_URL}/v1/tickets/internal",
                headers=_auth_header(),
                data=form,
            )
            r.raise_for_status()
            ticket = r.json()
        tags = ", ".join(tag["name"] for tag in ticket.get("tags", [])) or "—"
        linhas = [
            "Ticket criado com sucesso!",
            f"ID: {ticket['id']}  |  Ref: {ticket['external_id']}",
            f"Assunto: {ticket['subject']}",
            f"Tags: {tags}",
        ]

        # POST /v1/tickets/internal não aceita checklist (é form-encoded, sem o campo);
        # criar item a item aqui evita mudar a API só por isso.
        textos = [t for t in args.get("checklist_items") or [] if t.strip()]
        if textos:
            for texto in textos:
                await _post(f"/tickets/{ticket['id']}/checklist", {"text": texto})
            items = await _fetch_checklist(ticket["id"])
            linhas += ["", "=== CHECKLIST ===", _fmt_checklist(items)]

        return "\n".join(linhas)

    if name == "list_checklist":
        ticket_id = int(args["ticket_id"])
        items = await _fetch_checklist(ticket_id)
        if not items:
            return f"Ticket #{ticket_id} não tem checklist."
        return f"Checklist do ticket #{ticket_id}:\n{_fmt_checklist(items)}"

    if name == "add_checklist_items":
        ticket_id = int(args["ticket_id"])
        textos = [t for t in args["items"] if t.strip()]
        if not textos:
            return "Nenhum item informado."

        # Sequencial de propósito: a API deriva `position` de max(position)+1 por
        # request, então requests concorrentes embaralhariam a ordem.
        for texto in textos:
            await _post(f"/tickets/{ticket_id}/checklist", {"text": texto})

        items = await _fetch_checklist(ticket_id)
        plural = "itens adicionados" if len(textos) > 1 else "item adicionado"
        return f"{len(textos)} {plural} ao ticket #{ticket_id}:\n{_fmt_checklist(items)}"

    if name == "update_checklist_item":
        ticket_id = int(args["ticket_id"])
        novo_texto = args.get("text")
        is_done = args.get("is_done")
        if novo_texto is None and is_done is None:
            return "Nada a alterar: informe text e/ou is_done."

        items = await _fetch_checklist(ticket_id)
        if not items:
            return f"Ticket #{ticket_id} não tem checklist."

        alvo = _resolve_checklist_item(items, args.get("item_id"), args.get("item_text"))

        body: dict = {}
        if novo_texto is not None:
            body["text"] = novo_texto
        if is_done is not None:
            body["is_done"] = is_done
        await _patch(f"/tickets/{ticket_id}/checklist/{alvo['id']}", body)

        return (
            f"Item #{alvo['id']} atualizado no ticket #{ticket_id}.\n"
            f"{_fmt_checklist(await _fetch_checklist(ticket_id))}"
        )

    if name == "delete_checklist_item":
        ticket_id = int(args["ticket_id"])
        items = await _fetch_checklist(ticket_id)
        if not items:
            return f"Ticket #{ticket_id} não tem checklist."

        alvo = _resolve_checklist_item(items, args.get("item_id"), args.get("item_text"))
        await _delete(f"/tickets/{ticket_id}/checklist/{alvo['id']}")

        restantes = await _fetch_checklist(ticket_id)
        return (
            f"Item #{alvo['id']} ('{alvo['text']}') removido do ticket #{ticket_id}.\n"
            f"{_fmt_checklist(restantes)}"
        )

    if name == "list_tags":
        tags = await _get("/tags")
        if not tags:
            return "Nenhuma tag cadastrada."
        lines = [f"{t['id']:>3}  {t['color']}  {t['name']}" for t in tags]
        return "\n".join(lines)

    if name == "set_tag_color":
        tags = await _get("/tags")
        existing = next((t for t in tags if t["name"] == args["name"]), None)

        body = {"color": args["color"]}
        if args.get("description"):
            body["description"] = args["description"]

        if existing:
            tag = await _patch(f"/tags/{existing['id']}", body)
            return f"Tag '{tag['name']}' atualizada: cor = {tag['color']}."

        body["name"] = args["name"]
        tag = await _post("/tags", body)
        return f"Tag '{tag['name']}' criada: cor = {tag['color']}."

    if name == "update_tags":
        ticket_id = int(args["ticket_id"])
        desejadas = args["tags"]

        tags = await _get("/tags")
        por_nome = {t["name"]: t for t in tags}

        desconhecidas = [n for n in desejadas if n not in por_nome]
        if desconhecidas:
            disponiveis = ", ".join(sorted(por_nome)) or "(nenhuma)"
            return (
                f"Tag(s) não encontrada(s): {', '.join(desconhecidas)}.\n"
                f"Disponíveis: {disponiveis}"
            )

        tag_ids = [por_nome[n]["id"] for n in desejadas]
        ticket = await _put(f"/tickets/{ticket_id}/tags", {"tag_ids": tag_ids})
        aplicadas = ", ".join(t["name"] for t in ticket.get("tags", [])) or "—"
        return f"Ticket #{ticket_id} atualizado. Tags: {aplicadas}"

    return f"Ferramenta desconhecida: {name}"


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

async def main() -> None:
    global TOKEN
    if not API_KEY:
        TOKEN = await _resolve_token()

    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            server.create_initialization_options(),
        )


if __name__ == "__main__":
    asyncio.run(main())
