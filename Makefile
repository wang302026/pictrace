SHELL := /bin/bash
IMAGE ?= pictrace:1.0.0
# 多架构构建推送时使用的镜像名（例如 registry.example.com/team/pictrace:1.0.0）
REGISTRY_IMAGE ?= $(IMAGE)
PLATFORMS ?= linux/amd64,linux/arm64
PORT ?= 8000

.PHONY: help build buildx build-arm64 build-amd64 up down logs restart test lint dev clean

help:
	@echo "PictTrace Makefile targets:"
	@echo "  make build         Build local image ($(IMAGE)) for this machine's architecture"
	@echo "  make buildx        Multi-arch buildx (amd64 + arm64); add PUSH=1 to push $(REGISTRY_IMAGE)"
	@echo "  make build-arm64   Cross-build and --load single-platform arm64 image (needs QEMU on x86)"
	@echo "  make build-amd64   Build and --load single-platform amd64 image"
	@echo "  make up            docker compose up -d --build (then open http://localhost:$(PORT))"
	@echo "  make down          docker compose down"
	@echo "  make logs          Follow container logs"
	@echo "  make dev           Run without Docker on http://127.0.0.1:$(PORT)"
	@echo "  make test          Run unit tests with unittest"
	@echo "  make lint          compileall + node --check + basic file checks"

build:
	docker build -t $(IMAGE) .

buildx:
	docker buildx build --platform $(PLATFORMS) -t $(REGISTRY_IMAGE) $(if $(PUSH),--push,) .

build-arm64:
	docker buildx build --platform linux/arm64 --load -t $(IMAGE)-arm64 .

build-amd64:
	docker buildx build --platform linux/amd64 --load -t $(IMAGE)-amd64 .

up:
	docker compose up -d --build
	@echo "PictTrace -> http://localhost:$(PORT)"

down:
	docker compose down

logs:
	docker compose logs -f --tail=200 pictrace

restart: down up

test:
	python3 -m unittest discover -s tests -v

lint:
	python3 -m compileall -q app tests scripts
	node --check app/static/app.js
	python3 -m pip check || true
	@echo "lint ok"

dev:
	PICTRACE_DATA_DIR=$${PICTRACE_DATA_DIR:-./data} PICTRACE_HOST=0.0.0.0 PICTRACE_PORT=$(PORT) python3 -m uvicorn app.main:app --host 0.0.0.0 --port $(PORT)

clean:
	rm -rf build dist .pytest_cache **/__pycache__ app/__pycache__ app/adapters/__pycache__ tests/__pycache__