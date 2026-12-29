PREFIX ?= /usr/local
DESTDIR ?=
PYTHON ?= python3

BINDIR = $(PREFIX)/bin
LIBDIR = $(PREFIX)/lib/reich-theme-manager
SHAREDIR = $(PREFIX)/share/reich-theme-manager
APPSDIR = $(PREFIX)/share/applications
THEMEDIR = $(PREFIX)/share/themes
BINS = reich-theme reich-theme-manager reich-theme-switcher

.PHONY: all test install user-install uninstall clean

all: test

test:
	PYTHONPATH=lib $(PYTHON) -m unittest discover -s tests -v
	$(PYTHON) -m py_compile lib/reich_theme_manager/*.py bin/reich-theme bin/reich-theme-manager bin/reich-theme-switcher
	bash -n scripts/setup-athena-repo.sh

install:
	install -d "$(DESTDIR)$(BINDIR)" "$(DESTDIR)$(LIBDIR)/reich_theme_manager" \
		"$(DESTDIR)$(SHAREDIR)" "$(DESTDIR)$(APPSDIR)" "$(DESTDIR)$(THEMEDIR)"
	for bin in $(BINS); do install -m 755 "bin/$$bin" "$(DESTDIR)$(BINDIR)/$$bin"; done
	install -m 644 lib/reich_theme_manager/*.py "$(DESTDIR)$(LIBDIR)/reich_theme_manager/"
	rm -rf "$(DESTDIR)$(SHAREDIR)/previews" "$(DESTDIR)$(THEMEDIR)/Everblush-xfwm"
	cp -a share/previews "$(DESTDIR)$(SHAREDIR)/previews"
	cp -a share/themes/Everblush-xfwm "$(DESTDIR)$(THEMEDIR)/Everblush-xfwm"
	install -m 644 share/reich-theme-manager.desktop "$(DESTDIR)$(APPSDIR)/reich-theme-manager.desktop"
	@echo "Installed Reich Theme Manager into $(DESTDIR)$(PREFIX)."

user-install:
	$(MAKE) install PREFIX="$(HOME)/.local"

uninstall:
	rm -rf "$(DESTDIR)$(LIBDIR)" "$(DESTDIR)$(SHAREDIR)" "$(DESTDIR)$(THEMEDIR)/Everblush-xfwm"
	rm -f "$(DESTDIR)$(APPSDIR)/reich-theme-manager.desktop"
	for bin in $(BINS); do rm -f "$(DESTDIR)$(BINDIR)/$$bin"; done
	@echo "Removed Reich Theme Manager from $(DESTDIR)$(PREFIX)."

clean:
	rm -rf lib/reich_theme_manager/__pycache__ tests/__pycache__ bin/__pycache__
