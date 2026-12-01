# Local overrides from .env (ignored by Git); command-line values still win.
-include .env

PYTHON ?= python3
TARGET ?= core
SCOPE ?= tools
TOOL ?=
PYTHON_ENV ?= auto
APT_MIRROR ?=
WORDLISTS ?= none
VERIFY_TIMEOUT ?= 180
VERSION ?= 0.7.1
IMAGE ?= kali-tool-images:$(TARGET)-$(VERSION)
BUILD_VERSION ?= $(VERSION)
RELEASE_ROOT ?= releases
UNINSTALL_ARGS ?=
export TARGET SCOPE IMAGE VERSION BUILD_VERSION RELEASE_ROOT PYTHON_ENV APT_MIRROR WORDLISTS VERIFY_TIMEOUT

.PHONY: check lock approve-lock build run inventory test docs check-update release replay rollback uninstall

check:
	$(PYTHON) -m manager.build check --target "$$TARGET" --python-env "$$PYTHON_ENV"

lock:
	$(PYTHON) -m manager.build lock --target "$$TARGET" --scope "$$SCOPE" $(if $(TOOL),--tool "$$TOOL")

approve-lock:
	$(PYTHON) -m manager.build approve-lock --target "$$TARGET" --scope "$$SCOPE"

build:
	$(PYTHON) -m manager.build build --target "$$TARGET" --image "$$IMAGE" --python-env "$$PYTHON_ENV"

run:
	docker run --rm -it --platform linux/amd64 --pull=never "$$IMAGE"

inventory:
	@docker run --rm --platform linux/amd64 --pull=never --network none --cap-drop ALL --security-opt no-new-privileges --entrypoint /usr/local/bin/ktools "$$IMAGE" export --json

test:
	$(PYTHON) -m unittest discover -s tests -v

docs:
	$(PYTHON) -m manager.inventory docs

check-update:
	$(PYTHON) -m manager.build lock --target "$$TARGET" --refresh

release:
	$(PYTHON) -m manager.release publish --version "$$VERSION" --build-version "$$BUILD_VERSION" --root "$$RELEASE_ROOT"

replay:
	$(PYTHON) -m manager.release replay --version "$$VERSION" --root "$$RELEASE_ROOT"

rollback:
	$(PYTHON) -m manager.release rollback --version "$$VERSION" --root "$$RELEASE_ROOT"

uninstall:
	$(PYTHON) -m manager.cleanup $(UNINSTALL_ARGS)
