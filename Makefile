.PHONY: help up down build logs restart restart-api clean migrate migrate-create seed shell db-shell status test stripe-listen load-up load-down load-seed load-clean load-verify load-smoke load-read load-flow load-hot-wallet load-payments load-webhook load-race

DEMO_CUSTOMER ?= buyer-demo

help:
	@echo "Available commands:"
	@echo "  make up          - Start all services"
	@echo "  make down        - Stop all services"
	@echo "  make build       - Rebuild images"
	@echo "  make logs        - Show logs"
	@echo "  make restart     - Restart services"
	@echo "  make restart-api - Restart only API (reloads mounted .env)"
	@echo "  make stripe-listen - Forward Stripe webhooks to local API"
	@echo "  make clean       - Remove containers and volumes"
	@echo "  make migrate     - Run database migrations"
	@echo "  make migrate-create msg='message' - Create new migration"
	@echo "  make seed        - Reset and seed demo data (DEMO_CUSTOMER=buyer-demo)"
	@echo "  make test        - Run pytest"
	@echo "  make load-up     - Start mock Stripe + isolated load-test API containers"
	@echo "  make load-down   - Stop load-test containers"
	@echo "  make load-seed   - Seed load-test customers/wallets/orders"
	@echo "  make load-smoke  - Quick k6 sanity flow"
	@echo "  make load-read   - k6 read-only endpoints baseline"
	@echo "  make load-flow   - k6 create order -> pay -> cancel flow"
	@echo "  make load-hot-wallet - k6 flow against one shared wallet"
	@echo "  make load-payments - k6 payment creation through mock Stripe"
	@echo "  make load-webhook  - k6 signed Stripe webhook delivery"
	@echo "  make load-race     - k6 concurrent pay+cancel on one order"
	@echo "  make load-verify   - Verify load-test DB invariants"
	@echo "  make load-clean    - Delete load-test data"

up:
	docker compose up -d
	@echo "Services started. API available at http://localhost:8000"

down:
	docker compose down

build:
	docker compose build --no-cache

logs:
	docker compose logs -f

restart:
	docker compose restart

restart-api:
	docker compose restart api

stripe-listen:
	stripe listen --all-snapshot --forward-to localhost:8000/api/v1/webhooks/stripe

clean:
	docker compose down -v

migrate:
	docker compose exec api alembic upgrade head

migrate-create:
	docker compose exec api alembic revision --autogenerate -m "$(msg)"

seed:
	docker compose run --rm api sh -c "alembic upgrade head && python -m app.seed_demo --customer '$(DEMO_CUSTOMER)'"

shell:
	docker compose exec api python

db-shell:
	docker compose exec postgres psql -U ${POSTGRES_USER} -d ${POSTGRES_DB}

status:
	docker compose ps

test:
	uv run pytest -q

# --- Load tests (docker-compose.load.yml: isolated DB, mock Stripe, API, k6) ---

LOAD_COMPOSE ?= docker compose -f docker-compose.load.yml --profile tools
LOAD_PREFIX ?= loadtest
LOAD_CUSTOMERS ?= 50
LOAD_BALANCE ?= 1000000.00
LOAD_SAMPLE_ORDERS ?= 5
LOAD_DURATION ?= 30s
LOAD_READ_RATE ?= 100
LOAD_FLOW_RATE ?= 10
LOAD_HOT_RATE ?= 10
LOAD_PAYMENT_RATE ?= 20
LOAD_WEBHOOK_RATE ?= 20
LOAD_RACE_RATE ?= 10
LOAD_REPEAT ?= false
K6 = $(LOAD_COMPOSE) run --rm --no-deps k6 run
SEED = $(LOAD_COMPOSE) run --rm --no-deps api python /app/loadtests/seed.py \
	--prefix "$(LOAD_PREFIX)"

load-up:
	$(LOAD_COMPOSE) up -d --wait postgres mock-stripe api

load-down:
	$(LOAD_COMPOSE) down

load-seed: load-up
	$(SEED) --customers "$(LOAD_CUSTOMERS)" --balance "$(LOAD_BALANCE)" --orders "$(LOAD_SAMPLE_ORDERS)"

load-clean: load-up
	$(SEED) --clean-only

load-verify: load-up
	$(LOAD_COMPOSE) run --rm --no-deps api python /app/loadtests/verify.py --prefix "$(LOAD_PREFIX)"

load-smoke: load-seed
	$(K6) -e RATE=1 -e DURATION=1s /scripts/smoke.js

load-read: load-seed
	$(K6) -e RATE="$(LOAD_READ_RATE)" -e DURATION="$(LOAD_DURATION)" /scripts/read.js

load-flow: load-seed
	$(K6) -e RATE="$(LOAD_FLOW_RATE)" -e DURATION="$(LOAD_DURATION)" /scripts/order_flow.js

load-hot-wallet: load-seed
	$(K6) -e RATE="$(LOAD_HOT_RATE)" -e DURATION="$(LOAD_DURATION)" /scripts/hot_wallet.js

load-payments: load-seed
	$(K6) -e RATE="$(LOAD_PAYMENT_RATE)" -e DURATION="$(LOAD_DURATION)" /scripts/payments.js

load-webhook: load-seed
	$(K6) -e RATE="$(LOAD_WEBHOOK_RATE)" -e DURATION="$(LOAD_DURATION)" /scripts/webhook.js

load-race: load-seed
	$(K6) -e RATE="$(LOAD_RACE_RATE)" -e DURATION="$(LOAD_DURATION)" /scripts/race.js
