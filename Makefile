.PHONY: init up deploy down logs ps config

init:
	cp -n .env.example .env || true
	mkdir -p data

up:
	docker compose up -d --build

# Finish all builds before replacing any running service.
deploy:
	docker compose build
	docker compose up -d --no-build --wait

down:
	docker compose down

logs:
	docker compose logs -f --tail=100

ps:
	docker compose ps

config:
	docker compose config --quiet
