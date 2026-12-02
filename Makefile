# Convenience targets. Everything also works with plain `docker compose` commands (see README).

.PHONY: up down logs test eval seed reset mcp sample-docs

up:            ## build and start the whole stack
	docker compose up --build -d
	@echo "UI: http://localhost:3000   API: http://localhost:8000/docs   Traces: http://localhost:6006"

down:          ## stop the stack (data is kept)
	docker compose down

logs:
	docker compose logs -f api worker

test:          ## unit + integration tests (uses a separate copilot_test database)
	docker compose up -d db
	docker compose run --rm --no-deps migrate pytest -q

eval:          ## run the evaluation set against the running stack (needs GEMINI_API_KEY)
	docker compose exec api python -m eval.run_eval --min-pass-rate 0.8

seed:          ## re-seed the synthetic ads (dates relative to today)
	docker compose run --rm migrate python -m scripts.seed_ads

sample-docs:   ## regenerate sample_docs/ (brand guide PDF and campaign brief)
	docker compose run --rm --no-deps -v "$(CURDIR)/sample_docs:/out" migrate python -m scripts.make_sample_docs /out

mcp:           ## start the optional MCP server on :8765
	docker compose --profile mcp up --build -d mcp

reset:         ## delete ALL data (database, uploads, traces)
	docker compose down -v
