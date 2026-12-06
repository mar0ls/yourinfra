# Recompute requirements.lock from requirements.txt on Python 3.11, the version the image uses.
lock:
	docker run --rm -v "$(CURDIR)":/w -w /w python:3.11-slim sh -c \
	  "pip install -q pip-tools==7.7.0 && pip-compile -q --generate-hashes --strip-extras requirements.txt -o requirements.lock"

.PHONY: lock
