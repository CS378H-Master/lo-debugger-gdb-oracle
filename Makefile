# make check: re-record every triple under tests/ and diff against its golden.
# Requires the -g binaries next to the triples (tests/<name>.g.bin), built as tests/README.md says.
ORACLE := bin/lo-debugger-oracle
SCRIPTS := $(wildcard tests/*.script)

.PHONY: check
check:
	@fail=0; for s in $(SCRIPTS); do \
	  n=$${s%.script}; bin=$$n.g.bin; golden=$$n.transcript; input=$$n.input.txt; \
	  [ -x "$$bin" ] || { echo "SKIP $$n (no $$bin)"; continue; }; \
	  if [ -r "$$input" ]; then $(ORACLE) --batch "$$s" "$$bin" < "$$input" > "$$n.out" 2> "$$n.err"; \
	  else $(ORACLE) --batch "$$s" "$$bin" < /dev/null > "$$n.out" 2> "$$n.err"; fi; \
	  if diff -q "$$golden" "$$n.out" > /dev/null; then echo "ok   $$n"; rm -f "$$n.out" "$$n.err"; \
	  else echo "FAIL $$n"; diff "$$golden" "$$n.out" | head -20; fail=1; fi; \
	done; exit $$fail
