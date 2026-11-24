PYTHON ?= python3
TARGET ?= core
IMAGE ?= kali-tool-images:$(TARGET)-0.4.0
export TARGET IMAGE

.PHONY: check lock approve-lock build test docs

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
