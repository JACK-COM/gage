PIECE = gage
VERSION_FILE = src/gage/gagelib/__init__.py
include piece.mk

test: ## | Check the types, then run tests/ and the planted-drift selftest
	$(MYPY)
	python3 -m unittest discover -s tests -t .
	python3 src/gage/gage.py selftest
