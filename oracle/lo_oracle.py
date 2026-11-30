"""lo-debugger-oracle: gdb driven to speak the CS 378H P4 command set and transcript grammar.

Loaded into gdb with `source lo_oracle.py`. The `lo-batch` command reads the script named by
$LO_ORACLE_SCRIPT, runs it against the loaded program, and writes the transcript to the file
descriptor named by $LO_ORACLE_OUT_FD (stdout when unset). gdb's own output is left on gdb's
stdout, so the transcript stays clean when the wrapper redirects it.

gdb provides the mechanism (ptrace, int3, hardware watchpoints, DWARF, CFI unwinding, expression
evaluation). This module provides the policy the project pins down:

* `break <function>` means the function's first statement: the first line-table row inside the
  subprogram. gdb's own prologue analysis is not used.
* `step` and `next` follow the DWARF subset's rule: run instruction by instruction until the pc is
  exactly the start of a line-table row whose (function, line) differs from the starting one.
  `next` finishes any call it steps into; both finish out of code that is not an LO method or
  constructor (the runtime, libc, the C entry point) and single-step through the compiler's
  allocation thunks, so `step` over `new C(...)` stops in the constructor.
* A breakpoint hit, a step stop, a frame line and a watchpoint stop are reported as FILE:LINE where
  FILE is the source file's base name.
* Breakpoints and watchpoints share one numbering sequence that starts at 1.
* Values are rendered by lo_values.py; locals are listed in declaration order; a backtrace lists LO
  methods and constructors only, numbered from 0; the debuggee's exit code is decimal.
"""

import os
import re
import sys

import gdb

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lo_values  # noqa: E402

MAX_STEP_INSNS = 200000
THUNK_PREFIX = "lonew__"


class OracleError(Exception):
    pass


class _Program:
    """What the oracle knows about the loaded LO binary from its DWARF."""

    def __init__(self):
        self.symtab = None
        self.rows = {}          # pc -> line, for the LO compilation unit only
        self.row_pcs = []       # sorted pcs
        self.functions = []     # (name, start, end, symbol) for LO methods, ctors and Main.main
        self.c_entry = None     # (start, end) of the synthesized C `main`
        self._load()

    def _load(self):
        # The synthesized C entry point `main` is the one external subprogram of the LO unit.
        entry = gdb.lookup_global_symbol("main") or gdb.lookup_static_symbol("main")
        if entry is None or entry.symtab is None or not entry.symtab.filename.endswith(".lo"):
            raise OracleError("the program has no LO debug information (build it with -g)")
        self.symtab = entry.symtab
        for e in self.symtab.linetable():
            if e.line > 0 and e.pc not in self.rows:
                self.rows[e.pc] = e.line
        self.row_pcs = sorted(self.rows)
        for sym in self.symtab.global_block():
            if sym.is_function and sym.name == "main":
                start = int(sym.value().address)
                blk = gdb.block_for_pc(start)
                self.c_entry = (blk.start, blk.end)
        for sym in self.symtab.static_block():
            if not sym.is_function:
                continue
            start = int(sym.value().address)
            blk = gdb.block_for_pc(start)
            self.functions.append((sym.name, blk.start, blk.end, sym))
        self.functions.sort(key=lambda f: f[1])

    @property
    def file(self):
        return os.path.basename(self.symtab.filename)

    def function_at(self, pc):
        for f in self.functions:
            if f[1] <= pc < f[2]:
                return f
        return None

    def in_c_entry(self, pc):
        return self.c_entry is not None and self.c_entry[0] <= pc < self.c_entry[1]

    def exact_line(self, pc):
        return self.rows.get(pc)

    def containing_line(self, pc):
        """gdb's rule: the row with the greatest address <= pc, within the LO unit."""
        line = None
        for p in self.row_pcs:
            if p > pc:
                break
            line = self.rows[p]
        return line

    def first_row(self, func):
        _, start, end, _ = func
        for p in self.row_pcs:
            if start <= p < end:
                return p, self.rows[p]
        return None

    def rows_for_line(self, line):
        return [p for p in self.row_pcs if self.rows[p] == line]

    def functions_named(self, name):
        return [f for f in self.functions if f[0] == name]


class Oracle:
    def __init__(self, out):
        self.out = out
        self.prog = _Program()
        self.numbers = {}       # gdb breakpoint number -> ours
        self.points = {}        # ours -> dict(kind, bp, text, old)
        self.next_number = 1
        self.started = False
        self.exited = False
        self.exit_code = None
        self.errors = 0
        self.last_stop = None
        gdb.events.stop.connect(self._on_stop)
        gdb.events.exited.connect(self._on_exit)

    # ----- output ---------------------------------------------------------------------------
    def emit(self, line):
        self.out.write(line + "\n")
        self.out.flush()

    def fail(self, msg):
        self.errors += 1
        sys.stderr.write("lo-debugger-oracle: error: %s\n" % msg)
        sys.stderr.flush()

    # ----- events ---------------------------------------------------------------------------
    def _on_stop(self, event):
        self.last_stop = event

    def _on_exit(self, event):
        self.exited = True
        self.exit_code = getattr(event, "exit_code", None)

    def _resume(self, command):
        """Run a gdb resume command synchronously; returns the stop event or None if exited."""
        self.last_stop = None
        gdb.execute(command, to_string=True)
        return None if self.exited else self.last_stop

    # ----- locations --------------------------------------------------------------------------
    def loc(self, pc, exact_first=True):
        line = self.prog.exact_line(pc) if exact_first else None
        if line is None:
            line = self.prog.containing_line(pc)
        return "%s:%s" % (self.prog.file, line if line is not None else "?")

    def frame_loc(self, frame):
        sal = frame.find_sal()
        if sal and sal.symtab and sal.symtab.filename.endswith(".lo") and sal.line:
            return "%s:%d" % (os.path.basename(sal.symtab.filename), sal.line)
        return self.loc(frame.pc(), exact_first=False)

    # ----- reporting a stop -------------------------------------------------------------------
    def report_stop(self, event):
        """Render whatever gdb stopped for; returns True if the stop was a breakpoint/watchpoint."""
        if self.exited:
            self.report_exit()
            return True
        if isinstance(event, gdb.BreakpointEvent):
            # A write that is the last instruction of a statement traps at the next row's first
            # instruction; if a breakpoint sits there too, gdb reports both in one stop. Every
            # point that fired is reported, in numbering order.
            hits = sorted(n for n in (self.numbers.get(bp.number) for bp in event.breakpoints) if n is not None)
            for ours in hits:
                p = self.points[ours]
                if p["kind"] == "watch":
                    self.report_watch_hit(ours, p)
                else:
                    self.emit("Hit breakpoint %d: %s" % (ours, self.loc(gdb.selected_frame().pc())))
            return True
        if isinstance(event, gdb.SignalEvent):
            self.emit("Debuggee received signal %s" % event.stop_signal)
            return True
        return False

    def watch_value(self, p):
        value = gdb.Value(p["addr"]).cast(p["type"].pointer()).dereference()
        return lo_values.render_value(value)

    def report_watch_hit(self, ours, p):
        new = self.watch_value(p)
        self.emit("Hit watchpoint %d: %s at %s" % (ours, p["text"], self.frame_loc(gdb.selected_frame())))
        self.emit("Old value = %s" % p["old"])
        self.emit("New value = %s" % new)
        p["old"] = new

    def report_exit(self):
        code = self.exit_code if self.exit_code is not None else 0
        self.emit("Debuggee exited with code %d" % code)

    def eval_render(self, expr, with_fields=True):
        return lo_values.render_value(gdb.parse_and_eval(expr), with_fields)

    # ----- commands ---------------------------------------------------------------------------
    def require_running(self, what):
        if not self.started:
            raise OracleError("%s: the debuggee has not been started (use run)" % what)
        if self.exited:
            raise OracleError("%s: the debuggee has exited" % what)

    def cmd_run(self, arg):
        if self.started:
            raise OracleError("run: the debuggee is already running")
        self.started = True
        event = self._resume("run > /dev/null")
        self.report_stop(event)

    def cmd_continue(self, arg):
        self.require_running("continue")
        event = self._resume("continue")
        if not self.report_stop(event):
            self.emit("Stopped: %s" % self.frame_loc(gdb.selected_frame()))

    def new_point(self, kind, bp, text, **extra):
        n = self.next_number
        self.next_number += 1
        self.numbers[bp.number] = n
        self.points[n] = dict(kind=kind, bp=bp, text=text, **extra)
        return n

    def cmd_break(self, arg):
        arg = arg.strip()
        if not arg:
            raise OracleError("break: missing location")
        if arg.startswith("*"):
            pc = int(gdb.parse_and_eval(arg[1:]))
            bp = gdb.Breakpoint("*0x%x" % pc)
            func = self.prog.function_at(pc)
            name = func[0] if func else "?"
            n = self.new_point("break", bp, arg)
            self.emit("Breakpoint %d at %s (%s)" % (n, self.loc(pc, exact_first=False), name))
            return
        m = re.match(r"^(\S+?):(\d+)$", arg)
        if m:
            fname, line = m.group(1), int(m.group(2))
            if os.path.basename(fname) != self.prog.file:
                raise OracleError("break: unknown source file %s" % fname)
            pcs = self.prog.rows_for_line(line)
            if not pcs:
                raise OracleError("break: no code at %s:%d" % (self.prog.file, line))
            bp = gdb.Breakpoint("%s:%d" % (self.prog.file, line))
            func = self.prog.function_at(pcs[0])
            n = self.new_point("break", bp, arg)
            self.emit("Breakpoint %d at %s:%d (%s)" % (n, self.prog.file, line, func[0] if func else "?"))
            return
        funcs = self.prog.functions_named(arg)
        if not funcs:
            raise OracleError("break: no LO method or constructor named %s" % arg)
        if len(funcs) > 1:
            raise OracleError("break: %s names %d methods; use file:line" % (arg, len(funcs)))
        row = self.prog.first_row(funcs[0])
        if row is None:
            raise OracleError("break: %s has no line-table rows" % arg)
        pc, line = row
        bp = gdb.Breakpoint("*0x%x" % pc)
        n = self.new_point("break", bp, arg)
        self.emit("Breakpoint %d at %s:%d (%s)" % (n, self.prog.file, line, funcs[0][0]))

    def cmd_watch(self, arg):
        self.require_running("watch")
        expr = arg.strip()
        if not expr:
            raise OracleError("watch: missing expression")
        value = gdb.parse_and_eval(expr)
        if value.address is None:
            raise OracleError("watch: %s is not an lvalue" % expr)
        p = dict(addr=int(value.address), type=value.type)
        old = self.watch_value(p)
        bp = gdb.Breakpoint(expr, type=gdb.BP_WATCHPOINT, wp_class=gdb.WP_WRITE)
        n = self.new_point("watch", bp, expr, old=old, **p)
        self.emit("Hardware watchpoint %d: %s" % (n, expr))

    def cmd_delete(self, arg):
        try:
            n = int(arg.strip())
        except ValueError:
            raise OracleError("delete: expected a breakpoint number, got %r" % arg)
        p = self.points.pop(n, None)
        if p is None:
            raise OracleError("delete: no breakpoint or watchpoint %d" % n)
        self.numbers.pop(p["bp"].number, None)
        try:
            p["bp"].delete()
        except RuntimeError:
            pass  # gdb already removed it (a watchpoint whose frame has gone)

    def cmd_stepi(self, arg):
        self.require_running("stepi")
        event = self._resume("stepi")
        if not self.report_stop(event):
            self.emit("Stopped: %s" % self.loc(gdb.selected_frame().pc(), exact_first=False))

    def _is_call(self, pc):
        text = gdb.execute("x/i 0x%x" % pc, to_string=True)
        return "\tcall" in text or " call" in text

    def _finish_or_run(self):
        """Leave the current non-LO frame. gdb cannot unwind past the C entry point, and graded
        scripts never step past Main.main's return, so when finish is impossible the debuggee is
        simply allowed to run on (to the next breakpoint or to its exit)."""
        pc = gdb.selected_frame().pc()
        if self.prog.in_c_entry(pc) or gdb.selected_frame().older() is None:
            return self._resume("continue")
        try:
            return self._resume("finish")
        except gdb.error:
            return self._resume("continue")

    def _step(self, over_calls):
        name = "next" if over_calls else "step"
        self.require_running(name)
        frame = gdb.selected_frame()
        start_pc = frame.pc()
        start_rbp = int(frame.read_register("rbp"))
        start_func = self.prog.function_at(start_pc)
        start_line = self.prog.exact_line(start_pc)
        if start_line is None:
            start_line = self.prog.containing_line(start_pc)
        for _ in range(MAX_STEP_INSNS):
            pc = gdb.selected_frame().pc()
            was_call = over_calls and self._is_call(pc)
            event = self._resume("stepi")
            if self.report_stop(event):
                return
            if was_call:
                event = self._finish_or_run()
                if self.report_stop(event):
                    return
            pc = gdb.selected_frame().pc()
            func = self.prog.function_at(pc)
            if func is None:
                # Outside every LO method and constructor. The compiler's allocation thunks are
                # stepped through (so `step` over `new C(...)` reaches the constructor); the
                # runtime, libc and the C entry point are left in one go.
                sym = gdb.selected_frame().name() or ""
                if sym.startswith(THUNK_PREFIX) and not self.prog.in_c_entry(pc):
                    continue
                event = self._finish_or_run()
                if self.report_stop(event):
                    return
                pc = gdb.selected_frame().pc()
                func = self.prog.function_at(pc)
                if func is None:
                    continue
            line = self.prog.exact_line(pc)
            if line is None:
                continue
            rbp = int(gdb.selected_frame().read_register("rbp"))
            if func is not start_func or line != start_line or rbp != start_rbp:
                self.emit("Stopped: %s:%d" % (self.prog.file, line))
                return
        raise OracleError("%s: gave up after %d instructions" % (name, MAX_STEP_INSNS))

    def cmd_step(self, arg):
        self._step(over_calls=False)

    def cmd_next(self, arg):
        self._step(over_calls=True)

    def lo_frames(self):
        frames = []
        f = gdb.newest_frame()
        while f is not None:
            fn = f.function()
            if fn is not None and self.prog.function_at(f.pc()) is not None:
                frames.append(f)
            f = f.older()
        return frames

    def cmd_backtrace(self, arg):
        self.require_running("backtrace")
        for k, f in enumerate(self.lo_frames()):
            func = self.prog.function_at(f.pc())
            args = []
            try:
                block = f.block()
            except RuntimeError:
                block = None
            if block is not None:
                for sym in block:
                    if sym.is_argument and sym.name != "this":
                        args.append("%s=%s" % (sym.name, lo_values.render_arg(f.read_var(sym))))
            self.emit("#%d  %s (%s) at %s" % (k, func[0], ", ".join(args), self.frame_loc(f)))

    def cmd_info(self, arg):
        if arg.strip() != "locals":
            raise OracleError("info: only `info locals` is supported")
        self.require_running("info locals")
        f = gdb.selected_frame()
        try:
            block = f.block()
        except RuntimeError:
            self.emit("No locals.")
            return
        # gdb keeps a function block's symbols in DIE order, which the compiler emits in
        # declaration order; the stable sort by line is a safety net that keeps that order
        # for variables declared on one line.
        syms = [s for s in block if s.is_variable and not s.is_argument]
        syms.sort(key=lambda s: s.line)
        if not syms:
            self.emit("No locals.")
            return
        for s in syms:
            self.emit("%s = %s" % (s.name, lo_values.render_value(f.read_var(s))))

    def cmd_print(self, arg):
        self.require_running("print")
        expr = arg.strip()
        if not expr:
            raise OracleError("print: missing expression")
        self.emit("%s = %s" % (expr, self.eval_render(expr)))

    def cmd_x(self, fmt, arg):
        self.require_running("x")
        if fmt != "/1dw":
            raise OracleError("x: only x/1dw is supported")
        expr = arg.strip()
        addr = int(gdb.parse_and_eval(expr))
        value = int.from_bytes(gdb.selected_inferior().read_memory(addr, 4).tobytes(), "little", signed=True)
        self.emit("%s = %d" % (expr, value))

    def cmd_set(self, arg):
        self.require_running("set var")
        rest = arg.strip()
        if not rest.startswith("var "):
            raise OracleError("set: only `set var <lvalue> = <value>` is supported")
        assignment = rest[4:].strip()
        # LO's bool literals: gdb's C parser knows neither, and the DWARF type is boolean.
        assignment = re.sub(r"=\s*true\s*$", "= 1", assignment)
        assignment = re.sub(r"=\s*false\s*$", "= 0", assignment)
        gdb.execute("set var " + assignment, to_string=True)
        for p in self.points.values():
            if p["kind"] == "watch":
                try:
                    p["old"] = self.watch_value(p)
                except gdb.error:
                    pass

    # ----- the script loop --------------------------------------------------------------------
    def run_script(self, path):
        with open(path) as fh:
            lines = fh.read().splitlines()
        for raw in lines:
            text = raw.strip()
            if not text or text.startswith("#"):
                continue
            try:
                self.dispatch(text)
            except OracleError as e:
                self.fail(str(e))
            except gdb.error as e:
                self.fail("%s: %s" % (text, e))
            if self.exited and self._script_is_done(text):
                pass
        return self.errors == 0

    def _script_is_done(self, text):
        return False

    def dispatch(self, text):
        verb, _, rest = text.partition(" ")
        m = re.match(r"^x(/\S+)$", verb)
        if m:
            return self.cmd_x(m.group(1), rest)
        table = {
            "run": self.cmd_run, "r": self.cmd_run,
            "continue": self.cmd_continue, "c": self.cmd_continue,
            "break": self.cmd_break, "b": self.cmd_break,
            "watch": self.cmd_watch,
            "delete": self.cmd_delete, "d": self.cmd_delete,
            "stepi": self.cmd_stepi, "si": self.cmd_stepi,
            "step": self.cmd_step, "s": self.cmd_step,
            "next": self.cmd_next, "n": self.cmd_next,
            "backtrace": self.cmd_backtrace, "bt": self.cmd_backtrace,
            "info": self.cmd_info,
            "print": self.cmd_print, "p": self.cmd_print,
            "set": self.cmd_set,
        }
        fn = table.get(verb)
        if fn is None:
            raise OracleError("unknown command: %s" % text)
        fn(rest)


class LoBatch(gdb.Command):
    """lo-batch [SCRIPT]: run a P4 command script and print the transcript ($LO_ORACLE_SCRIPT)."""

    def __init__(self):
        super().__init__("lo-batch", gdb.COMMAND_USER)

    def invoke(self, arg, from_tty):
        path = arg.strip() or os.environ.get("LO_ORACLE_SCRIPT", "")
        if not path:
            raise gdb.GdbError("lo-batch: no script given")
        fd = os.environ.get("LO_ORACLE_OUT_FD")
        out = os.fdopen(int(fd), "w", closefd=False) if fd else sys.stdout
        try:
            oracle = Oracle(out)
        except OracleError as e:
            sys.stderr.write("lo-debugger-oracle: error: %s\n" % e)
            gdb.execute("quit 1")
            return
        ok = oracle.run_script(path)
        out.flush()
        gdb.execute("quit %d" % (0 if ok else 1))


class LoPrint(gdb.Command):
    """lo-print EXPR: print an LO value the way the P4 transcript renders it."""

    def __init__(self):
        super().__init__("lo-print", gdb.COMMAND_DATA)

    def invoke(self, arg, from_tty):
        gdb.write("%s = %s\n" % (arg.strip(), lo_values.render_value(gdb.parse_and_eval(arg))))


LoBatch()
LoPrint()
