# AidFlow — convenience targets.
# Each target maps to a plain docker compose / bash command (see README for the
# no-make equivalents).

.PHONY: up down reset test seed openapi logs schema preflight ci-local

# The runtime image ships without tests/, pip and pytest, so the suite is run
# by scripts/api_tests.sh: it copies the tests into the running api container,
# installs the pinned test tools for that container only, and runs pytest
# against the compose database (start the stack first: `make up`).

up:
	docker compose up --build

down:
	docker compose down

reset:
	docker compose down -v
	docker compose up --build

test:
	bash scripts/api_tests.sh

seed:
	bash client/seed_demo.sh

openapi:
	bash client/export_openapi.sh

logs:
	docker compose logs -f

schema:
	python scripts/validate_schemas.py

preflight:
	bash scripts/preflight.sh

ci-local:
	docker compose config -q
	docker compose up -d --build db api
	bash scripts/wait_for_api.sh
	bash scripts/api_tests.sh
	python scripts/validate_schemas.py
	docker compose build web
