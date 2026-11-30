# lo-debugger-oracle

Stock `gdb`, driven so that it accepts the CS 378H Project 4 command set and prints the Project 4
transcript grammar. It is the oracle behind the published debugger conformance triples: every
golden transcript in `p4-debugger-tests/` was recorded with this tool, in the course grading image,
and the autograder compares a team's batch-mode transcript against those goldens byte for byte.

Teams can use it to record goldens for the triples they author, and to see what the grammar looks
like on their own `-g` binaries. It is not a model debugger: it is gdb plus a few hundred lines of
Python that choose where to stop and how to print.

## Requirements

- `gdb` with Python support. The goldens were recorded with **gdb 12.1** (Ubuntu 22.04's
  `gdb 12.1-0ubuntu1~22.04`), which is what the grading image ships. Other versions should behave
  the same because the tool does not rely on gdb's prologue analysis or stepping logic, but only
  the pinned version is checked.
- A no-PIE x86-64 LO binary built with debug information: `loc -g --emit-asm`, assembled with
  `as --64 --gdwarf-5`, linked with `cc -no-pie … liblo_runtime.a -lpthread -ldl -lm`.

## Usage

```sh
bin/lo-debugger-oracle --batch <script> <binary>      # transcript on stdout
bin/lo-debugger-oracle <binary>                        # interactive gdb with `lo-print <expr>` loaded
bash bin/lo-debugger-oracle --batch <script> <binary> # same, for a copy that lost its executable bit
```

Batch mode reads the command script line by line (blank lines and `#` comments are skipped),
runs it, and writes the transcript to stdout. The debuggee's own stdout is discarded; its stdin is
inherited, so `lo-debugger-oracle --batch prog.script prog < prog.input.txt` feeds the program.
Exit status is 0 when every command ran, 1 when a command failed (the transcript up to that point
is still printed and the error is on stderr), 2 on usage errors.

Recording a golden for a triple you wrote:

```sh
bin/lo-debugger-oracle --batch mytest.script ./mytest.g.bin > mytest.transcript
```

Record twice and diff: a golden that is not reproducible is not a golden.

## Commands

Exactly the handout's table. Nothing else is accepted.

| Command | Transcript line(s) |
|---|---|
| `run`, `continue` | nothing of their own; the stop or exit they reach |
| `break <function>` | `Breakpoint N at FILE:L (FN)` |
| `break <file>:<line>` | `Breakpoint N at FILE:L (FN)` |
| `break *<address>` | `Breakpoint N at FILE:L (FN)` (not used in graded scripts) |
| `delete <n>` | nothing |
| `step`, `next`, `stepi` | `Stopped: FILE:L` (`stepi` is not used in graded scripts) |
| `backtrace` | one `#K  FN (ARGS) at FILE:L` per LO frame |
| `info locals` | `NAME = V` per local, or `No locals.` |
| `print <expr>` | `EXPR = V` |
| `x/1dw <expr>` | `EXPR = V` |
| `set var <lvalue> = <value>` | nothing (`<value>` may be an LO literal: an integer, `true` or `false`) |
| `watch <expr>` | `Hardware watchpoint N: EXPR` |
| a breakpoint hit | `Hit breakpoint N: FILE:L` |
| a watchpoint hit | `Hit watchpoint N: EXPR at FILE:L`, `Old value = V`, `New value = V` |
| the debuggee exiting | `Debuggee exited with code D` |

## Conventions the goldens pin down

These are the places where a debugger has a choice. The goldens follow the rules below; a team's
debugger must make the same choices to match them.

1. **Stops are reported by exact line-table row.** `Hit breakpoint` and `Stopped:` lines name the
   row whose address equals the pc. `FILE` is the source file's base name.
2. **`break <function>` means the function's first statement**: the first line-table row inside
   the subprogram (the one carrying `prologue_end`), not the function's entry address. The name is
   the subprogram's `DW_AT_name`; a constructor is named after its class. A name shared by several
   methods is an error in this tool, and graded scripts do not use one.
3. **`break <file>:<line>` requires a row on that line.** No sliding to a later line.
4. **`step` and `next` single-step until the pc is exactly the start of a row whose (function, line)
   differs from where the step began, or that belongs to a different frame.** Consequences:
   - Returning from a method lands mid-statement in the caller, so stepping continues to the
     caller's *next* row. `next` on the last line of a method stops at the line after the call.
   - `step` over `new C(...)` goes through the compiler's allocation thunk and stops in the
     constructor's first statement. A class without a declared constructor has nothing to stop in.
   - Code that is not an LO method or constructor (the runtime, libc, the C entry point) is
     left in one go. Stepping past the return of `Main.main` therefore runs the program to its
     exit; graded scripts use `continue` there, as the handout asks.
   - `next` finishes any call it steps into; a breakpoint or watchpoint inside the call is still
     reported and ends the step.
5. **A watchpoint stop names the line containing the pc after the write** (the first row at or
   before it), because the trap fires on the instruction after the store, which is usually not a row
   start. A write that ends a statement therefore reports the next statement's line. If a breakpoint
   sits on that instruction too, both are reported, in numbering order.
6. **Breakpoints and watchpoints share one numbering from 1**, in the order they were set.
7. **Backtraces list LO methods and constructors only**, newest first, numbered from 0. Frames of
   the runtime, libc and the C entry point are omitted. A caller's line is the line of its call.
   `ARGS` are `name=V` separated by `, `, omit `this`, and show a non-null reference as `<heap>`.
8. **`info locals` lists locals in declaration order** and never lists parameters or `this`.
9. **Values**: `int` and registers as signed decimal; `bool` as `true`/`false`; a `String` as its
   contents in double quotes, unescaped; a null reference as `null`; an object as
   `Class@<heap> (f = V, ...)` using its *dynamic* class (read through the class descriptor), fields
   in declaration order with inherited fields first. Inside that list a reference prints as
   `Class@<heap>` without its own fields, a `String` field prints its contents, and an object with no
   fields prints as `Class@<heap>` with no parenthesis. `print obj.field` and `print this.field`
   follow gdb's expression syntax (`.` works on references).
10. **Exit codes** are decimal; a program whose `main` returns 48 ends the transcript with
    `Debuggee exited with code 48`.

## Layout

```
bin/lo-debugger-oracle   shell entry point
oracle/lo_oracle.py      the commands, stepping rules and transcript rendering (runs inside gdb)
oracle/lo_values.py      LO value rendering from the object header, class descriptor and DWARF
tests/                   the published triples; `make check` re-records each and diffs
```

`make check` needs the reference binaries for the triples; see `tests/README.md`.
