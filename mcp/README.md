# Aegis MCP Server

Servidor MCP que conecta Claude Code ao Aegis, permitindo consultar, criar e gerenciar tickets diretamente do chat.

## Pré-requisitos

- Python 3.11+ (SDK `mcp` 2.x)
- Aegis rodando localmente ou em produção
- Claude Code CLI instalado

## Instalação

```bash
cd aegis/mcp
python -m venv .venv
.venv/bin/pip install -r requirements.txt   # Windows: .venv\Scripts\pip
```

O `requirements.txt` é exportado do `uv.lock`, com hashes
(`uv export --no-dev --format requirements-txt --frozen -o requirements.txt`). Com uv: `uv sync`.

**Vindo do SDK 1.x (`mcp<2`):** o servidor usa a API do `mcp` 2.x. Num venv antigo, rode de novo
`pip install -r requirements.txt` e reinicie o Claude Code; com o SDK antigo, o `server.py` falha ao importar.

## Testes

```bash
cd aegis/mcp
uv run pytest                      # protocolo em memória, sem a API do Aegis
uv run mypy server.py tests
```

## Configuração

O servidor suporta dois modos de autenticação.

### Opção 1 — Token JWT (recomendado)

Obtenha seu token via curl ou qualquer cliente HTTP:

```bash
curl -X POST http://localhost:8000/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email": "seu@email.com", "password": "suasenha"}'
```

Copie o `access_token` retornado.

### Opção 2 — Email + Senha

O servidor faz login automaticamente no startup. Útil para desenvolvimento.

## Registrar no Claude Code

Edite `~/.claude.json` e adicione em `mcpServers`:

```json
{
  "mcpServers": {
    "aegis": {
      "command": "python",
      "args": ["/caminho/absoluto/para/aegis/mcp/server.py"],
      "env": {
        "AEGIS_BASE_URL": "http://localhost:8000",
        "AEGIS_TOKEN": "seu-jwt-aqui"
      }
    }
  }
}
```

**Com email/senha:**

```json
{
  "mcpServers": {
    "aegis": {
      "command": "python",
      "args": ["/caminho/absoluto/para/aegis/mcp/server.py"],
      "env": {
        "AEGIS_BASE_URL": "http://localhost:8000",
        "AEGIS_EMAIL": "seu@email.com",
        "AEGIS_PASSWORD": "suasenha"
      }
    }
  }
}
```

Optional: `AEGIS_MCP_PROJECT_TAGS` (comma-separated tag names, e.g. `"Aegis,Telemetria"`) restricts the
`project` field of `create_ticket` to that list. Unset, any tag name is accepted.

Após salvar, reinicie o Claude Code. O servidor aparecerá como ferramenta disponível.

## Ferramentas disponíveis

| Ferramenta | Descrição |
|---|---|
| `list_tickets` | Lista tickets com filtros (status, prioridade, tags, busca) |
| `get_ticket` | Detalhe completo: info + conversa + notas internas |
| `add_note` | Adiciona nota interna a um ticket |
| `update_status` | Altera o status do ticket |
| `create_ticket` | Abre um ticket interno (bug, melhoria, sugestão) |
| `list_tags` | Lista as tags cadastradas (nome, cor, descrição) |
| `set_tag_color` | Cria ou atualiza a cor de uma tag (requer admin) |
| `update_tags` | Substitui as tags de um ticket existente (por nome) |
| `list_checklist` | Lista os itens da checklist de um ticket, com id e progresso |
| `add_checklist_items` | Adiciona um ou mais itens à checklist, na ordem informada |
| `update_checklist_item` | Marca/desmarca como concluído e/ou altera o texto de um item |
| `delete_checklist_item` | Remove um item da checklist |

## Exemplos de uso no Claude Code

```
"Quais tickets estão abertos e não atribuídos?"
"Me mostra os detalhes do ticket 42 com a conversa completa."
"Adiciona uma nota no ticket 15 dizendo que o problema foi reproduzido."
"Fecha o ticket 23."
"Abre um ticket de bug: login quebrado no Safari, prioridade alta."
"Quebra o ticket 60 em subtarefas: modelagem, endpoints, tela, deploy."
"Marca 'modelagem' como concluído no ticket 60."
```
