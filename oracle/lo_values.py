"""Rendering of LO values for the P4 transcript grammar.

Runs inside gdb's embedded Python. Everything here follows the published contracts:

* `runtime-abi.md`: every object starts with a 16-byte header whose first word is a pointer to
  the class descriptor, whose first word in turn is the NUL-terminated class name; the first LO
  field is at offset 16. A `String` is an object whose `u32 length` is at offset 16 and whose
  UTF-8 bytes start at offset 20.
* `dwarf-subset-reference.md`: `int` is a 4-byte signed base type, `bool` a 1-byte boolean,
  every class is a `class_type` (gdb shows it as `struct`) referenced through a `pointer_type`,
  fields are `DW_TAG_member`s with absolute offsets, and a subclass carries one
  `DW_TAG_inheritance` at offset 0.

Grammar for a value V (project handout):
    int / register       signed decimal
    bool                 true | false
    String               the contents in double quotes
    null reference       null
    object               Class@<heap> (f = V, ...) using the object's dynamic class;
                         a reference held in a field prints as Class@<heap>, without its fields
"""

import gdb

HEADER_SIZE = 16
STRING_LEN_OFFSET = 16
STRING_DATA_OFFSET = 20
STRING_CLASS = "String"
MAX_STRING_BYTES = 65536


def _read(addr, n):
    if n <= 0:
        # read_memory rejects a zero count on newer gdb; an empty String has nothing to read.
        return b""
    return gdb.selected_inferior().read_memory(addr, n).tobytes()


def _read_u32(addr):
    return int.from_bytes(_read(addr, 4), "little", signed=False)


def _read_u64(addr):
    return int.from_bytes(_read(addr, 8), "little", signed=False)


def _read_cstring(addr, limit=256):
    out = bytearray()
    while len(out) < limit:
        chunk = _read(addr + len(out), 16)
        i = chunk.find(b"\0")
        if i >= 0:
            out += chunk[:i]
            break
        out += chunk
    return out.decode("utf-8", errors="replace")


def dynamic_class_name(obj_addr):
    """The dynamic class of the object at obj_addr, read through the class descriptor."""
    desc = _read_u64(obj_addr)
    return _read_cstring(_read_u64(desc))


def string_contents(obj_addr):
    n = _read_u32(obj_addr + STRING_LEN_OFFSET)
    n = min(n, MAX_STRING_BYTES)
    return _read(obj_addr + STRING_DATA_OFFSET, n).decode("utf-8", errors="replace")


def _code(t):
    return t.strip_typedefs().code


def is_reference_type(t):
    return _code(t) == gdb.TYPE_CODE_PTR


def class_fields(class_name):
    """[(name, byte offset, gdb.Type)] for the class, inherited fields first, declaration order."""
    try:
        t = gdb.lookup_type("struct " + class_name)
    except gdb.error:
        return []
    out = []

    def walk(ty, base):
        for f in ty.strip_typedefs().fields():
            if f.is_base_class:
                walk(f.type, base + f.bitpos // 8)
            elif f.name is not None:
                out.append((f.name, base + f.bitpos // 8, f.type))

    walk(t, 0)
    return out


def render_scalar(value):
    """int / bool / register values."""
    t = value.type.strip_typedefs()
    if t.code == gdb.TYPE_CODE_BOOL:
        return "true" if int(value) else "false"
    return str(int(value))


def render_reference(addr, with_fields):
    """A non-null reference. with_fields=True renders `Class@<heap> (f = V, ...)`."""
    cls = dynamic_class_name(addr)
    if cls == STRING_CLASS:
        return '"' + string_contents(addr) + '"'
    if not with_fields:
        return cls + "@<heap>"
    parts = []
    for name, off, ftype in class_fields(cls):
        parts.append("%s = %s" % (name, render_field(addr + off, ftype)))
    if not parts:
        return cls + "@<heap>"
    return "%s@<heap> (%s)" % (cls, ", ".join(parts))


def render_field(addr, ftype):
    t = ftype.strip_typedefs()
    if t.code == gdb.TYPE_CODE_PTR:
        target = _read_u64(addr)
        if target == 0:
            return "null"
        return render_reference(target, with_fields=False)
    if t.code == gdb.TYPE_CODE_BOOL:
        return "true" if _read(addr, 1)[0] else "false"
    size = t.sizeof if t.sizeof in (1, 2, 4, 8) else 8
    return str(int.from_bytes(_read(addr, size), "little", signed=True))


def render_value(value, with_fields=True):
    """Render a gdb.Value as the grammar's V."""
    t = value.type.strip_typedefs()
    if t.code == gdb.TYPE_CODE_PTR:
        addr = int(value)
        if addr == 0:
            return "null"
        return render_reference(addr, with_fields)
    if t.code in (gdb.TYPE_CODE_INT, gdb.TYPE_CODE_BOOL, gdb.TYPE_CODE_CHAR, gdb.TYPE_CODE_ENUM):
        return render_scalar(value)
    if t.code == gdb.TYPE_CODE_FUNC:
        # `print $rip`-style values: render the address as a signed integer, as a register.
        return str(int(value.address))
    return str(int(value))


def render_arg(value):
    """ARGS in a backtrace line: non-null references are shown as <heap>."""
    t = value.type.strip_typedefs()
    if t.code == gdb.TYPE_CODE_PTR:
        return "null" if int(value) == 0 else "<heap>"
    return render_scalar(value)
