# SwimTab file publications behind Traefik

## Где что находится

| Задача | Каталог |
| --- | --- |
| Изменить интерфейс панели | `desk/src/` |
| Изменить страницу «Мой старт» | `backend/athlete_pages/` |
| Изменить API и права доступа | `backend/`, `shared/` |
| Собрать приложение и установщик Windows | [syncagent/](syncagent/README.md) |
| Настроить FTP, каталог и выдачу файлов | `ftp/`, `catalog/`, `nginx/` |
| Настроить контейнер панели и прокси API | `panel/` |
| Обслуживать сервер и резервные копии | [docs/panel-operations.md](docs/panel-operations.md), `scripts/`, `systemd/` |

Проверки лежат рядом с кодом. В `desk/tests/` находятся браузерные сценарии, в `backend/tests/` и `ftp/tests/` — проверки Python. Файлы `*_test.go` проверяют Sync и не входят в EXE. [Конфигурация CI](.github/workflows/ci.yml) показывает, какие проверки выполняются на GitHub.

В `incident/` собраны материалы сетевого инцидента. [Переход на S3](docs/s3-proposal.md) пока остаётся предложением.

## SwimTab Panel

Вкладка **«Мой старт»** создаёт `athletes.html` непосредственно рядом с оригинальным `index.html` выбранного соревнования. LENEX разбирает `LenexPy`, страницу формирует независимый production-модуль с Jinja2 (`backend/athlete_pages/`). Обзор работы, структура модулей, тесты и требования к файловым правам — [docs/athletes-page.md](docs/athletes-page.md).

**[panel.swimtab.ru](https://panel.swimtab.ru)** — закрытая панель управления
публикациями и FTP-доступами. В одном `docker-compose.yml` работают
`http`, `ftp`, `catalog`, `panel-api` и `panel-web`; публичные результаты
обслуживаются отдельно от административного API.

- **Главный администратор** входит с теми же `FTP_USER` и `FTP_PASSWORD`, что
  используются основным FTP-подключением Splash. Эта учётная запись сохраняет
  полные FTP-права внутри корня публикаций и защищена от изменения в панели.
- Новые пользователи создаются в SQLite с Argon2id-хешами паролей; для них
  применяется матрица разрешений на создание, замену, папки, удаление и
  переименование. Поддерживаются любой год и все серии независимо.
- Публикации и события считываются из настоящего каталога и журнала;
  вымышленные данные есть только в явно включённом режиме `?demo=1`.
- **Новые FTP-пользователи требуют FTPS.** Пока не задан действующий TLS
  сертификат, их вход закрыт; старый FTP-пользователь продолжает работать.
- База находится в `private/panel-state/` (вне опубликованных файлов),
  ежедневные проверенные копии — в `private/panel-backups/`.

Практические сведения по запуску и восстановлению —
[операционная документация](docs/panel-operations.md). Интерфейс — в `desk/`,
серверная часть — в `backend/`, общая ACL-политика — в `shared/`.

## SwimTab competition catalog

The `catalog` service scans `data/<year>/<series>/<code>/index.html` every
60 seconds and publishes `/catalog.json` through nginx. It extracts the title,
session dates and source update time from SPLASH HTML without changing uploads.
The static SwimTab homepage can fetch this JSON at runtime, including from a
different origin. Catalog state persists in the `catalog-data` Docker volume.
Nginx rejects direct requests for dotfiles (for example `/.env` and
`/.bash_history`) anywhere in the publication tree.

See [the version 1 integration contract](docs/catalog-contract.md) for the exact
schema, missing-field handling, deployment commands and deletion semantics.

This repository is a Docker Compose version of the Ansible playbook:

- FTP upload into `./data`
- nginx serves the same `./data` directory as an HTTP file index
- existing Traefik exposes nginx as HTTPS using Docker labels
- FTP ports are published directly on the host

## Why FTP is not routed through Traefik by default

Traefik can route generic TCP connections, but FTP is not just one connection. In passive mode the client connects to port `21`, then opens a second data connection to one of the configured passive ports. Because of that, FTP is much easier and more predictable when port `21` and the passive range are published directly.

For a single-port upload protocol, prefer SFTP. An optional SFTP example is included in `docker-compose.sftp.example.yml`.

## Requirements

- Docker with the Compose plugin
- Existing Traefik container
- Traefik Docker provider enabled
- Traefik attached to the existing external Docker network `proxy`
- Traefik entrypoints named `web` and `websecure`
- Traefik certificate resolver named `letsencrypt`
- DNS for `HTTP_HOST` and `HTTP_ORIGIN_HOST` routed to the correct public / origin endpoints

## Setup

```bash
git clone <repo-url> file-share-traefik-compose
cd file-share-traefik-compose
make init
nano .env
```

Edit `.env`:

```env
HTTP_HOST=files.example.com
HTTP_ORIGIN_HOST=origin.files.example.com
FTP_USER=ftpdeploy
FTP_PASSWORD=use-a-strong-password
FTP_PASV_ADDRESS=203.0.113.10
PANEL_HOST=panel.swimtab.ru
```

Start the stack:

```bash
docker compose up -d --build
```

Or with Make:

```bash
make up
```

## Updating an existing deployment

After updating the checkout, run `make deploy`. It builds application images
before replacing running containers, then waits for services to start (and for
the FTP healthcheck). Uploaded files and the catalog volume are preserved.
Schedule the update between FTP transfers: recreating FTP disconnects clients.

The locally built `ftp` and `catalog` services use `pull_policy: build`,
so ordinary `docker compose up -d` also builds current sources. `docker compose
restart` only restarts the existing containers and does **not** deploy code
changes. Do not use `--no-build` for an update unless the build has just succeeded.

**One-time cleanup for deployments from the old Live stack:** removing a service
from Compose does not automatically stop an orphaned container. After confirming
that the Compose project is named `file-share`, remove only its old Live container:

```sh
docker ps -aq \
  --filter label=com.docker.compose.project=file-share \
  --filter label=com.docker.compose.service=live \
  | xargs -r docker rm -f
```

Do not use `docker compose down -v`: the `catalog-data` volume is persistent.
The retired `live-data` volume may be retained temporarily for rollback. The
optional SFTP service is a separate Compose overlay; using `--remove-orphans`
without that overlay can inadvertently remove SFTP too.

For the actual Space Web retirement on 18 December 2026, including deployment
checks and rollback materials, see [the change record](docs/live-retirement-2026-12-18.md).

## Firewall / cloud security group

Open these inbound TCP ports:

```text
80, 443          handled by existing Traefik
21               FTP control port
40000-40100      FTP passive data ports
```

If you change `FTP_PASSIVE_MIN_PORT` / `FTP_PASSIVE_MAX_PORT`, update the firewall too.

## Usage

Upload via FTP:

```bash
ftp files.example.com
# user: ftpdeploy
# password: value from FTP_PASSWORD
```

Or with lftp:

```bash
lftp -u ftpdeploy,'use-a-strong-password' ftp://files.example.com
```

Then open:

```text
https://files.example.com
```

## Optional SFTP instead of FTP

SFTP is usually cleaner than FTP because it uses one TCP port. Start the optional SFTP service:

```bash
docker compose -f docker-compose.yml -f docker-compose.sftp.example.yml up -d
```

Default SFTP port is `2222` on the host:

```bash
sftp -P 2222 sftpdeploy@your-server
```

To route SFTP through Traefik TCP instead of direct `ports`, Traefik needs a dedicated TCP entrypoint, for example `:2222`. Since SSH has no TLS SNI, domain-based routing will not work for plain SSH/SFTP; `HostSNI(\`*\`)` catches all traffic on that entrypoint.

## Files

```text
.
├── docker-compose.yml
├── docker-compose.sftp.example.yml
├── .env.example
├── ftp/
│   ├── Dockerfile
│   └── server.py
├── catalog/
│   ├── Dockerfile
│   └── collector.py
├── nginx/
│   ├── default.conf
│   └── unavailable.html
├── docs/
│   └── catalog-contract.md
└── Makefile
```

## Notes

- `./data` is ignored by Git except for `.gitkeep`.
- nginx mounts `./data` read-only.
- FTP writes into the same `./data` directory.
- The legacy Splash account retains plaintext FTP compatibility; dedicated
  managed FTP accounts enforce TLS on both control and data channels. Set
  `FTP_TLS_CERTFILE=/tls/fullchain.pem` and
  `FTP_TLS_KEYFILE=/tls/privkey.pem` when trusted certificate files exist in
  `private/ftp-tls/`. Do not disable managed-account TLS on a public server.
