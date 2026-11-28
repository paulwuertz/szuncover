.PHONY: coverage docs

coverage:
	python -m unittest discover -s tests/
	python -m coverage run --source=szuncover -m unittest discover -s tests/
	python -m coverage report -m
	python -m coverage html

docs:
	sphinx-build -W --keep-going -b html docs docs/_build/html
