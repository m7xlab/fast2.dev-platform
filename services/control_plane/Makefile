# fast2dev Control Plane — convenience targets.
#
# Most users will only need ``make qa-visual``. Build / push / deploy is
# handled inline in the dev workflow (see ``build.sh``) because the image
# tag includes a timestamp and digest-pinned rollout is not amenable to a
# fully canned target.

PYTHON ?= python3
SCRIPT := scripts/qa_visual.py
URL    ?= https://data.fast2.dev/
USER   ?= administrator
PASS   ?= BG8pW7XaZIhPDyR4a1Ib4mdn
SHOTS  ?= /tmp/qa_screenshots

.PHONY: help qa-visual qa-visual-install clean-qa-shots

help:
	@echo "Targets:"
	@echo "  qa-visual          Run end-to-end Playwright QA against \$$URL"
	@echo "  qa-visual-install  Install Playwright + Chromium (run once)"
	@echo "  clean-qa-shots     Remove /tmp/qa_screenshots"
	@echo ""
	@echo "Overrides: make qa-visual URL=https://staging.fast2.dev/ USER=..."

qa-visual-install:
	$(PYTHON) -m pip install --upgrade pip
	$(PYTHON) -m pip install playwright
	$(PYTHON) -m playwright install chromium
	$(PYTHON) -m playwright install-deps chromium || true

qa-visual:
	@if ! $(PYTHON) -c 'import playwright' 2>/dev/null; then \
		echo "playwright missing. Run 'make qa-visual-install' first."; \
		exit 2; \
	fi
	$(PYTHON) $(SCRIPT) --url "$(URL)" --user "$(USER)" --password "$(PASS)" --shots-dir "$(SHOTS)"

clean-qa-shots:
	rm -rf "$(SHOTS)"
