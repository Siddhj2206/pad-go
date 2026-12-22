.PHONY: test overlay audit compat
test:
	python3 -m unittest discover -s tests -v
overlay:
	bash scripts/sdk.sh
	bash scripts/overlay.sh
audit: test overlay compat
	python3 -m scripts.audit
compat:
	python3 -m scripts.compat
