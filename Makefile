PYTHON ?= python3
TARGET ?= core
VERSION ?= 0.6.0
IMAGE ?= kali-tool-images:$(TARGET)-$(VERSION)
BUILD_VERSION ?= $(VERSION)
RELEASE_ROOT ?= releases
export TARGET IMAGE VERSION BUILD_VERSION RELEASE_ROOT

.PHONY: check lock approve-lock build test docs check-update release replay rollback

check:
	$(PYTHON) -m manager.build check --target "$$TARGET"

lock:
	$(PYTHON) -m manager.build lock --target "$$TARGET"

approve-lock:
	$(PYTHON) -m manager.build approve-lock --target "$$TARGET"

build:
	$(PYTHON) -m manager.build build --target "$$TARGET" --image "$$IMAGE"

test:
	$(PYTHON) -m unittest discover -s tests -v

docs:
	$(PYTHON) -m manager.inventory docs

check-update:
	$(PYTHON) -m manager.build lock --target "$$TARGET" --refresh-conda

release:
	$(PYTHON) -m manager.release publish --version "$$VERSION" --build-version "$$BUILD_VERSION" --root "$$RELEASE_ROOT"

replay:
	$(PYTHON) -m manager.release replay --version "$$VERSION" --root "$$RELEASE_ROOT"

rollback:
	$(PYTHON) -m manager.release rollback --version "$$VERSION" --root "$$RELEASE_ROOT"
