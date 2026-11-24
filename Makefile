PYTHON ?= python3
IMAGE ?= kali-tool-images:core-0.1.0
export IMAGE

.PHONY: check lock approve-lock build test

check:
	$(PYTHON) -m manager.build check

lock:
	$(PYTHON) -m manager.build lock

approve-lock:
	$(PYTHON) -m manager.build approve-lock

build:
	$(PYTHON) -m manager.build build --image "$$IMAGE"

test:
	$(PYTHON) -m unittest discover -s tests -v
