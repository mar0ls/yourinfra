DOC = yourinfra-manual

$(DOC).pdf: $(DOC).tex $(wildcard img/*.png)
	latexmk -lualatex -interaction=nonstopmode -halt-on-error -outdir=build $(DOC).tex
	cp build/$(DOC).pdf $@

clean:
	rm -rf build

.PHONY: clean
