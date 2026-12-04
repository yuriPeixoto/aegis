# Aegis — Deploy

## Ambiente de produção

> Reference setup. The real values of an installation (host names, database server, ports used by other
> services on the same machine) belong in that installation's private notes, not in this repository.

- **Domínio:** `aegis.example.com`
- **Servidor:** Debian, Apache, Python 3.14 (`/usr/local/bin/python3.14`, compilado da fonte com `make altinstall` — o `/usr/bin/python3` do sistema não é usado pelo Aegis)
- **Backend:** gunicorn em `127.0.0.1:8000`. Se o servidor for compartilhado, confira as portas ocupadas (`ss -ltnp`) antes de testar em outra porta
- **Deploy:** SFTP (upload manual de arquivos)
- **Arquivos do backend:** `/opt/aegis/api/`
- **PostgreSQL de produção:** `db.internal` (`AEGIS_DATABASE_URL` no `.env`)
- **Redis:** não é usado pelo Aegis
- **Acesso:** root (sem necessidade de sudo)

---

## Procedimento de deploy

### 1. Frontend

```bash
# Na máquina local:
cd frontend
npm run build
# Sobe a pasta dist/ via SFTP para o diretório servido pelo Apache
```

### 2. Backend

Sobe `api/app/` via SFTP para `/opt/aegis/api/app/` (substitui os arquivos alterados).

Se a release mudou dependências (`api/uv.lock` e `api/requirements.txt` no diff), não instale por cima do venv
em uso: suba os dois arquivos e recrie o venv como em [Recriar o venv](#recriar-o-venv-dependências-ou-versão-do-python).

### 3. Migrations (rodar sempre — inofensivo se não houver nada novo)

**Extensões do PostgreSQL (uma vez por banco, antes da migration 049):** a busca usa `unaccent` e
`pg_trgm` ([ADR-015](adr/015-postgres-ticket-search.md)). Crie-as como superusuário (ou como dono do banco,
já que as duas são *trusted*) antes do `alembic upgrade`:

```sql
CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
```

Para desfazer, só depois de `alembic downgrade 048`: `DROP EXTENSION pg_trgm; DROP EXTENSION unaccent;`.

```bash
cd /opt/aegis/api && venv/bin/alembic upgrade head
```

> **Não pular este passo.** Se houver coluna nova no modelo e a migration não rodar,
> o backend sobe mas todas as requisições que tocam aquela tabela retornam 500.

### 4. Reiniciar o backend e o worker

```bash
systemctl restart aegis aegis-worker
systemctl status aegis aegis-worker
```

O `aegis-worker` usa o mesmo código e o mesmo venv da API: reinicie os dois juntos, sempre depois das
migrations (ver [aegis-worker](#aegis-worker-webhooks-e-tarefas-periódicas)).

---

## Dependências: `uv.lock` e `requirements.txt`

As dependências ficam em `api/pyproject.toml` (produção em `[project]`, ferramentas em `[dependency-groups] dev`)
e as versões exatas em `api/uv.lock`, que resolve para todas as plataformas (Linux incluído). O servidor não
precisa de uv: instala pelo `api/requirements.txt`, exportado do lock com versões e hashes. O CI falha se os dois
divergirem.

```bash
# Na máquina de desenvolvimento, dentro de api/
uv sync                                # venv local com o grupo dev
uv lock --upgrade-package fastapi      # sobe um pacote (ou `uv lock --upgrade` para todos)
uv export --no-dev --format requirements-txt --frozen -o requirements.txt
```

O `gunicorn` é dependência declarada (travado na versão do servidor) e entra no `requirements.txt` como os demais.

## Recriar o venv (dependências ou versão do Python)

Usado na migração 3.11 → 3.14 (#1440, 28/09/2026) e sempre que o `uv.lock` mudar. Mantém o venv antigo como
rollback instantâneo.

```bash
cd /opt/aegis/api
mv venv venv_backup
/usr/local/bin/python3.14 -m venv venv
venv/bin/pip install --require-hashes -r requirements.txt
venv/bin/python -m compileall app -q    # sanity check de sintaxe
```

Antes de reiniciar o serviço, teste o venv novo numa porta livre (confira com `ss -ltnp`):

```bash
venv/bin/gunicorn app.main:app --worker-class uvicorn.workers.UvicornWorker --bind 127.0.0.1:18001
curl -s http://127.0.0.1:18001/health   # {"status":"healthy"}
```

Depois `systemctl restart aegis` e acompanhe `/var/log/aegis_api_err.log`.

**Rollback:**

```bash
cd /opt/aegis/api && rm -rf venv && mv venv_backup venv && systemctl restart aegis
```

> **Descompasso de versão:** o `target-version` do ruff e o `python_version` do mypy em `api/pyproject.toml` (hoje `py314`) e o `requires-python` precisam bater com o Python de produção. Um `ruff format` em versão maior que a do servidor já derrubou o serviço com `SyntaxError` (PEP 758, `except A, B:` sem parênteses, válido só a partir do 3.14).

---

## Verificando logs

### Erros do backend (tracebacks Python — principal fonte de diagnóstico)

```bash
tail -n 50 /var/log/aegis_api_err.log
# Acompanhar em tempo real:
tail -f /var/log/aegis_api_err.log
```

### Acessos HTTP

```bash
tail -n 50 /var/log/aegis_api.log
```

> **`Control server error: Permission denied: '/var/www/.gunicorn'`:** o gunicorn 25 abre um control socket (usado pelo `gunicornc`) no `HOME` do usuário, que para o `www-data` não é gravável. O Aegis não usa o `gunicornc`, então o service file passa `--no-control-socket` (#775). Se a mensagem aparecer, a unit em uso ainda não tem a opção.

### Eventos do systemd (start/stop/restart)

```bash
journalctl -u aegis -n 50 --no-pager
```

---

## Service file

Localização: `/etc/systemd/system/aegis.service`

```ini
[Unit]
Description=Aegis API (FastAPI + Gunicorn)
After=network.target

[Service]
User=www-data
Group=www-data
WorkingDirectory=/opt/aegis/api
EnvironmentFile=/opt/aegis/api/.env
ExecStart=/opt/aegis/api/venv/bin/gunicorn app.main:app \
    --workers 2 \
    --worker-class uvicorn.workers.UvicornWorker \
    --bind 127.0.0.1:8000 \
    --no-control-socket \
    --access-logfile /var/log/aegis_api.log \
    --error-logfile /var/log/aegis_api_err.log
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

Se alterar o service file:

```bash
systemctl daemon-reload
systemctl restart aegis
```

---

## aegis-worker: webhooks e tarefas periódicas

Desde a 1.11.0 (ADR-014), um segundo processo, `python -m app.worker`, roda ao lado da API:

- **Entrega dos webhooks** para os sistemas de origem. A API só grava cada webhook na tabela `outbox_events`, na
  mesma transação da mudança; o worker entrega com novas tentativas (30 s, 2 min, 10 min, 30 min e depois de hora
  em hora) e desiste com motivo depois de 24 h ou com um 4xx que não adianta repetir. Cada tentativa fica em
  `outbox_deliveries`.
- **Tarefas periódicas**, cada uma atrás de um advisory lock e registrada em `job_runs`:

| Job | Quando | O quê |
|-----|--------|-------|
| `escalation` | a cada 30 min | Avalia as regras de escalação: um aviso por estado do ticket ([sla.md](sla.md#escalation)) |
| `sla_breach` | a cada 5 min | Registra em `sla_events` os prazos de SLA e de primeira resposta que passaram |
| `auto_close` | todo dia às 02:00 | Avisa e fecha tickets em `pending_closure` sem atividade (se ligado em Configurações) |
| `cleanup` | todo dia às 03:00 | Apaga da outbox o que foi entregue há 30 dias, as desistências e os `job_runs` com mais de 90, e os `alert_events` (idempotência dos alertas) com mais de 90 dias |
| `calendar_reminders` | todo dia às 08:00 | Lembretes de plantão e treinamento do dia seguinte |
| `stalled_digest` | segunda às 08:00 | Resumo semanal dos tickets parados no sino de quem as regras avisam |

Os horários seguem `AEGIS_SCHEDULER_TIMEZONE` (padrão `America/Cuiaba`). Um job atrasado (worker parado na hora)
roda assim que o worker volta; um restart não repete o que já rodou. Não há cron nem usuário de serviço.

### Service file do worker

Localização: `/etc/systemd/system/aegis-worker.service`

```ini
[Unit]
Description=Aegis worker (webhook outbox and periodic jobs)
After=network.target

[Service]
User=www-data
Group=www-data
WorkingDirectory=/opt/aegis/api
EnvironmentFile=/opt/aegis/api/.env
ExecStart=/opt/aegis/api/venv/bin/python -m app.worker
Restart=always
RestartSec=5
StandardOutput=append:/var/log/aegis_worker.log
StandardError=append:/var/log/aegis_worker.log

[Install]
WantedBy=multi-user.target
```

O `WorkingDirectory` precisa ser o da API: os anexos das respostas são lidos de `uploads/` na hora da entrega.
Uma instância basta; uma segunda (por engano ou durante uma troca) não entrega nada em dobro nem roda um job duas
vezes.

```bash
systemctl daemon-reload
systemctl enable --now aegis-worker
tail -f /var/log/aegis_worker.log
```

### Rodar um job na mão

```bash
cd /opt/aegis/api
runuser -u www-data -- venv/bin/python -m app.worker run-once auto_close --dry-run   # mostra o que faria e desfaz
runuser -u www-data -- venv/bin/python -m app.worker run-once escalation              # roda de verdade
```

O resultado sai em JSON. O `--dry-run` desfaz tudo e não registra nada. Pela tela, escalação e lembretes têm o
botão de rodar agora (`POST /v1/escalation/run`, `POST /v1/calendar/reminders/run`), que passa pelo mesmo lock e
responde 409 se o worker estiver rodando o job naquele momento.

### Conferir

```sql
-- Últimas execuções de cada job
SELECT job, trigger, status, started_at, result, error
FROM job_runs ORDER BY started_at DESC LIMIT 20;

-- Webhooks parados ou que desistiram
SELECT id, ticket_id, event_type, status, attempts, next_attempt_at, last_error
FROM outbox_events WHERE status <> 'delivered' ORDER BY id DESC LIMIT 50;
```

### Webhooks: o que o receptor recebe

POST com corpo JSON `{"event": <tipo>, ...}` e os headers:

| Header | Conteúdo |
|--------|----------|
| `X-Aegis-Signature` | `sha256=<HMAC-SHA256 do corpo com o webhook_secret da fonte>` |
| `X-Aegis-Event` | O tipo do evento (`status_changed`, `agent_reply`, …) |
| `X-Aegis-Delivery` | Id do evento na outbox. A entrega é *at least once*: o receptor pode usar o id para descartar uma repetição |

Os eventos de um mesmo ticket chegam na ordem em que aconteceram. A URL e o segredo são lidos da fonte na hora
da entrega: corrigir a URL de uma fonte também corrige o que está na fila para ela.

### Vindo do cron (até a 1.10.0)

Até a 1.10.0, um `run_job.sh` no crontab do root fazia login com um usuário admin de serviço e chamava as rotas
de escalação e auto-close. Depois de ver o worker rodando os jobs (`job_runs`), apague as linhas do crontab, o
script e desative o usuário de serviço.

---

## Antes do go-live: importação histórica do GF

```bash
php artisan aegis:import-history --dry-run  # validar primeiro
php artisan aegis:import-history             # importar de verdade
```

O comando está em `gestao_frota/app/Console/Commands/ImportTicketsToAegis.php`.
