# SwimTab file publications behind Traefik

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
- This FTP configuration has `ssl_enable=NO`, matching the original playbook. For sensitive uploads over the public Internet, prefer SFTP or enable FTPS explicitly.
