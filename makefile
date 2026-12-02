.PHONY: help test typecheck
.SILENT:

# Pinned, so a mypy release never fails a commit the code did not change.
MYPY = uvx --quiet --from mypy==2.4.1 mypy

help: ## | List all available commands
	echo "Available commands in this makefile"
	@grep -E '^[a-zA-Z0-9_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
	| sed -n 's/^\(.*\): \(.*\)##\(.*\)/\1\3/p' \
	| column -t -s '|'

test: ## | Check the types, then run tests/ and the planted-drift selftest
	$(MYPY)
	python3 -m unittest discover -s tests -t .
	python3 src/gage/gage.py selftest

typecheck: ## | Type-check src/gage as Python 3.11 reads it ([tool.mypy] in pyproject.toml)
	$(MYPY)
