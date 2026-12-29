SHELL := /bin/bash
VERSION := $(shell cat VERSION)

.PHONY: all check test packages repo iso vm-live vm-install clean release

all: check

check: test

test:
	./scripts/test.sh

packages:
	./scripts/build-packages.sh

repo: packages
	./scripts/build-repo.sh

iso:
	./scripts/build-iso.sh

vm-live:
	./scripts/run-vm.sh live

vm-install:
	./scripts/run-vm.sh install

release: check packages repo iso
	./scripts/release.sh

clean:
	rm -rf build/ work/ iso/*.iso out/
	find src tests -name __pycache__ -type d -prune -exec rm -rf {} +
