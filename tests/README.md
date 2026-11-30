# tests

The published Project 4 conformance triples, one `<name>.lo` + `<name>.script` + `<name>.transcript`
(+ `<name>.input.txt` when the program reads input). They are the same files as
`lo-testing/p4-debugger-tests/`; this copy is the oracle's own regression suite.

`make check` (from the repository root) re-records every `<name>.script` against `<name>.g.bin` and
diffs the result with `<name>.transcript`. Build the binaries with the reference toolchain first:

```sh
loc -g --emit-asm name.g.s name.lo
as --64 --gdwarf-5 -o name.g.o name.g.s
cc -no-pie -o name.g.bin name.g.o liblo_runtime.a -lpthread -ldl -lm
```

Binaries and intermediate files are git-ignored. Run the check with gdb 12.1, the version the
goldens were recorded with: the repository's `nix develop` shell and its `Dockerfile` both provide
it (see the top-level README), as does the course grading image.
