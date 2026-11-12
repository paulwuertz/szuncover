.PHONY: coverage

coverage:
	python -m unittest discover -s tests/
	python -m coverage run --source=szuncover -m unittest discover -s tests/
	python -m coverage report -m
	python -m coverage html
