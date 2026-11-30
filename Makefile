.PHONY: test demo

test:
	@for d in builds/*/; do \
		echo "== $$d"; \
		(cd $$d && python3 -m unittest -q 2>&1) || exit 1; \
	done

demo:
	@for d in builds/*/; do \
		for f in $$d*.py; do \
			case $$(basename $$f) in test_*|_*) continue;; esac; \
			echo "== $$f"; \
			(cd $$d && python3 $$(basename $$f) demo > /dev/null) || exit 1; \
		done; \
	done; echo "all demos ran"
