# Aegis MCP Server

Servidor MCP que integra o Aegis ao Claude Code, permitindo consultar e gerenciar tickets diretamente no chat.

## Setup

Veja [mcp/README.md](../mcp/README.md) para instalação e configuração.

---

## Ferramentas disponíveis

### `list_tickets`

Lista tickets com filtros opcionais.

**Filtros:**

| Parâmetro | Tipo | Valores aceitos | Descrição |
|---|---|---|---|
| `status` | string | `open`, `in_progress`, `resolved`, `closed` | Filtra por status |
| `priority` | string | `low`, `medium`, `high`, `urgent` | Filtra por prioridade |
| `search` | string | qualquer texto | Busca no assunto, descrição e mensagens (ver abaixo) |
| `tags` | array de string | nomes de tag | Tickets com **qualquer** uma das tags; sem diferenciar maiúsculas |
| `active_only` | boolean | `true` / `false` | Apenas tickets abertos ou em andamento |
| `unassigned` | boolean | `true` / `false` | Apenas tickets sem responsável |
| `stalled` | boolean | `true` / `false` | Apenas os tickets parados: a escalação já avisou e nada mudou desde então, do parado há mais tempo ao mais recente. Ignora os outros filtros ([sla.md](sla.md#escalation)) |
| `mine` | boolean | `true` / `false` | Apenas os seus tickets |
| `assigned_to_user_id` | integer | ID do usuário | Tickets de um responsável (ignorado com `mine`) |
| `limit` | integer | 1–100 (padrão: 20) | Quantidade máxima de resultados |
| `offset` | integer | ≥ 0 (padrão: 0) | Pula os N primeiros, para paginar |

**Tags.** Os nomes viram `tag_ids` pelo `GET /tags`. Um nome que não existe devolve a lista de tags
cadastradas, sem buscar nada. É o jeito de listar os tickets de um projeto (`tags: ["Aegis"]`).

**Busca** ([ADR-015](adr/015-postgres-ticket-search.md)):
- não diferencia acento nem maiúsculas: "manutencao" acha "Manutenção" e "manutençao";
- olha assunto, descrição e mensagens, inclusive notas internas; cada palavra vale como prefixo
  ("manut" acha "manutenção"), e o plural de palavras em -ão/-ção também casa;
- tolera erro de digitação no assunto ("abastecimeto");
- um termo com cara de referência (`SUP-2026-0012`, `AEGIS-`) busca só na referência; uma palavra como
  "aegis" **não** casa a referência `AEGIS-…`; um número também casa o ID do ticket;
- com busca, o resultado vem por relevância, e cada ticket em que o termo não está no assunto ganha a
  linha `Encontrado em (descrição | mensagem | nota interna): …` com o trecho (o termo entre «»).

**Exemplos de uso:**

```
"Quais tickets estão abertos?"
"Me mostra os tickets urgentes não atribuídos"
"Tem algum ticket relacionado a login?"
"Liste os 5 tickets de maior prioridade em andamento"
"Quais tickets da tag Aegis estão abertos?"
```

---

### `get_ticket`

Retorna os detalhes completos de um ticket: informações gerais, checklist de progresso (quando houver), histórico de conversa e notas internas.

**Parâmetros:**

| Parâmetro | Tipo | Obrigatório | Descrição |
|---|---|---|---|
| `ticket_id` | integer | ✅ | ID numérico do ticket |
| `messages_limit` | integer | — | Quantas mensagens recentes incluir (padrão: 10) |

**Exemplos de uso:**

```
"Me dá os detalhes do ticket 42"
"Mostra o ticket 15 com as últimas 20 mensagens"
"O que está acontecendo no ticket SUP-2026-0432?"
```

---

### `add_note`

Adiciona uma nota interna a um ticket. Notas são visíveis apenas para a equipe — não são enviadas ao cliente.

**Parâmetros:**

| Parâmetro | Tipo | Obrigatório | Descrição |
|---|---|---|---|
| `ticket_id` | integer | ✅ | ID do ticket |
| `body` | string | ✅ | Conteúdo da nota |

**Exemplos de uso:**

```
"Adiciona uma nota no ticket 15 dizendo que o problema foi reproduzido localmente"
"Nota no ticket 8: aguardando retorno do cliente sobre os logs"
```

---

### `update_status`

Altera o status de um ticket.

**Parâmetros:**

| Parâmetro | Tipo | Obrigatório | Valores aceitos |
|---|---|---|---|
| `ticket_id` | integer | ✅ | — |
| `status` | string | ✅ | `open`, `in_progress`, `resolved`, `closed` |

**Exemplos de uso:**

```
"Fecha o ticket 23"
"Coloca o ticket 10 em andamento"
"Marca o ticket 5 como resolvido"
```

---

### `create_ticket`

Abre um ticket interno no Aegis (equivalente a usar "Reportar Problema" no portal).

**Parâmetros:**

| Parâmetro | Tipo | Obrigatório | Valores aceitos | Padrão |
|---|---|---|---|---|
| `subject` | string | ✅ | — | — |
| `description` | string | ✅ | — | — |
| `type` | string | — | `bug`, `improvement`, `suggestion` | `bug` |
| `priority` | string | — | `low`, `medium`, `high`, `urgent` | `medium` |
| `project` | string | — | nome do projeto (aplica a tag correspondente) | — |
| `assign_to_me` | boolean | — | `true` / `false` | `false` |
| `checklist_items` | array de string | — | subtarefas já criadas na abertura, na ordem informada | — |

**Exemplos de uso:**

```
"Abre um bug: login quebrado no Safari, prioridade alta"
"Cria um ticket de melhoria: adicionar paginação na listagem de fontes"
"Reporta um bug urgente: erro 500 ao fechar ticket com anexo"
"Abre um ticket de onboarding do cliente X com as etapas: scripts SQL, sync de veículos, cron, deploy"
```

---

### `list_attachments`

Lista os anexos de um ticket (`#id  nome  (tipo, tamanho)`), com `[interno]` nos que são só da equipe. `get_ticket` também mostra esses anexos.

### `download_attachment`

Baixa um anexo (`attachment_id`) para o disco local e devolve o caminho — em seguida dá pra abrir com Read (imagens, PDFs e texto). Salva por padrão em `<tmp>/aegis-attachments/`; `save_dir` sobrescreve. Em ambiente sem `mod_xsendfile` (dev local) o corpo vem vazio e a ferramenta avisa.

### `upload_attachment`

Anexa um arquivo local (`file_path`) a um ticket. **Interno por padrão** (`is_internal=true`); passe `false` só para anexo não sensível. Mesmos tipos e limite (10 MB) do upload pela UI.

## Checklist de progresso

Quebra um chamado grande (desenho de módulo, onboarding de cliente) em subtarefas marcáveis — o mesmo painel que aparece na lateral do ticket no dashboard. O percentual é sempre derivado (`concluídos/total`), nunca setado à mão. Ver [ADR-010](adr/010-ticket-checklist-progress.md).

Cada alteração dispara o webhook `checklist_updated` com o snapshot completo, então o espelho somente-leitura no Gestão de Frotas acompanha sem trabalho extra.

### Como um item é identificado

`update_checklist_item` e `delete_checklist_item` aceitam **`item_id`** (preciso, obtido via `list_checklist`) ou **`item_text`**. O casamento por texto tenta o texto exato primeiro e, se não achar, substring — sempre ignorando maiúsculas/minúsculas.

Se o texto casar com mais de um item, **a chamada falha listando os candidatos com id e nada é alterado**. É deliberado: marcar o item errado seria silencioso, enquanto um erro que mostra os candidatos custa só mais uma mensagem.

### `list_checklist`

| Parâmetro | Tipo | Obrigatório | Descrição |
|---|---|---|---|
| `ticket_id` | integer | ✅ | ID do ticket |

Saída: progresso (`concluídos/total`) e um item por linha, no formato `[x] #id  texto`.

### `add_checklist_items`

| Parâmetro | Tipo | Obrigatório | Descrição |
|---|---|---|---|
| `ticket_id` | integer | ✅ | ID do ticket |
| `items` | array de string | ✅ | Textos dos itens, na ordem em que devem aparecer |

Os itens entram no fim da checklist existente. A criação é sequencial de propósito: a API deriva a posição de `max(position)+1` a cada request, então requests concorrentes embaralhariam a ordem.

### `update_checklist_item`

| Parâmetro | Tipo | Obrigatório | Descrição |
|---|---|---|---|
| `ticket_id` | integer | ✅ | ID do ticket |
| `item_id` | integer | — | ID do item (use um destes: `item_id` ou `item_text`) |
| `item_text` | string | — | Texto do item |
| `is_done` | boolean | — | `true` marca como concluído, `false` desmarca |
| `text` | string | — | Novo texto do item |

Informe ao menos um de `is_done` / `text` — sem nenhum dos dois a chamada é recusada em vez de virar um no-op silencioso.

### `delete_checklist_item`

| Parâmetro | Tipo | Obrigatório | Descrição |
|---|---|---|---|
| `ticket_id` | integer | ✅ | ID do ticket |
| `item_id` | integer | — | ID do item (use um destes: `item_id` ou `item_text`) |
| `item_text` | string | — | Texto do item |

**Exemplos de uso:**

```
"Quebra o ticket 60 em subtarefas: modelagem, endpoints, tela de cadastro, deploy"
"Como está a checklist do ticket 1049?"
"Marca 'endpoints' como concluído no ticket 60"
"Desmarca o item 3 do ticket 60 — voltou atrás"
"Renomeia o item 'tela de cadastro' do ticket 60 para 'tela de cadastro + validação'"
"Remove o item 'deploy' do ticket 60"
```

### Limitação conhecida

Não há como **reordenar** itens: a `position` só é escrita na criação e o `PATCH` da API não a aceita. Reordenar exigiria endpoint novo — a ordem é definida pela ordem em que os itens são adicionados.
