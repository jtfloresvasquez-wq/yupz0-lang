#!/usr/bin/env python3
"""
yzc - the compiler for YupZ0, a small, fast, compiled language.

Pipeline:  .yz source -> tokens -> syntax tree -> type check + LLVM IR
           -> LLVM optimizer (-O3) -> native object file -> linked executable.

No C or C++ source is ever generated. The only outside programs used are:
  * llvmlite (pip)  - Python bindings to LLVM: optimizer + machine code.
  * zig (pip "ziglang") - used ONLY as a linker that bundles a C runtime
    library (for printf/malloc). clang or gcc are used if zig is missing.

Usage:
  python yzc.py hello.yz            -> builds hello(.exe)
  python yzc.py hello.yz --run      -> builds and runs it
  python yzc.py hello.yz --fast     -> drops safety checks (bounds, /0)
  python yzc.py hello.yz --emit-ir  -> also writes hello.ll (LLVM IR)
  python yzc.py hello.yz --portable -> code for any x86-64 CPU, not just this one
"""

import argparse
import os
import shutil
import struct
import subprocess
import sys

VERSION = "0.3.0"

# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class YupZ0Error(Exception):
    def __init__(self, msg, line=0, col=0):
        super().__init__(msg)
        self.msg, self.line, self.col = msg, line, col

    def pretty(self, src, path):
        out = f"{path}:{self.line}:{self.col}: error: {self.msg}"
        lines = src.split("\n")
        if 1 <= self.line <= len(lines):
            text = lines[self.line - 1]
            out += f"\n  {self.line:>4} | {text}\n       | {' ' * max(self.col - 1, 0)}^"
        return out


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------

KEYWORDS = {
    "job", "pin", "box", "when", "or", "otherwise", "spin", "each", "over",
    "in", "by", "give", "quit", "next", "say", "zone", "and", "not", "yes",
    "no", "int", "num", "bool", "text",
}

OPERATORS = [
    "..<", "..=", "|>", "->", "==", "!=", "<=", ">=", "+=", "-=", "*=", "/=",
    "%=", "+", "-", "*", "/", "%", "<", ">", "=", "(", ")", "[", "]", "{",
    "}", ",", ":", "@", ";",
]


class Tok:
    __slots__ = ("kind", "val", "line", "col")

    def __init__(self, kind, val, line, col):
        self.kind, self.val, self.line, self.col = kind, val, line, col

    def __repr__(self):
        return f"Tok({self.kind},{self.val!r})"


def lex(src, line=1, col=1):
    toks = []
    i, n = 0, len(src)
    depth = 0  # inside ( ) or { } newlines are ignored

    def add(kind, val, l, c):
        toks.append(Tok(kind, val, l, c))

    while i < n:
        c = src[i]
        if c == "\n":
            if depth == 0 and toks and toks[-1].kind != "NL":
                add("NL", "\n", line, col)
            i += 1
            line += 1
            col = 1
            continue
        if c in " \t\r":
            i += 1
            col += 1
            continue
        if src.startswith("~~", i):  # comment to end of line
            while i < n and src[i] != "\n":
                i += 1
            continue
        sl, sc = line, col
        if c == '"':
            parts, i, line, col = lex_string(src, i, line, col)
            add("STR", parts, sl, sc)
            continue
        if c.isdigit():
            j = i
            while j < n and (src[j].isdigit() or src[j] == "_"):
                j += 1
            is_float = False
            if j + 1 < n and src[j] == "." and src[j + 1].isdigit():
                is_float = True
                j += 1
                while j < n and (src[j].isdigit() or src[j] == "_"):
                    j += 1
            if j < n and src[j] in "eE" and (is_float or True):
                k = j + 1
                if k < n and src[k] in "+-":
                    k += 1
                if k < n and src[k].isdigit():
                    is_float = True
                    j = k
                    while j < n and src[j].isdigit():
                        j += 1
            text = src[i:j].replace("_", "")
            if is_float:
                add("FLOAT", float(text), sl, sc)
            else:
                v = int(text)
                if v >= 2 ** 63:
                    raise YupZ0Error("number too big for int (max 9223372036854775807)", sl, sc)
                add("INT", v, sl, sc)
            col += j - i
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            word = src[i:j]
            add("KW" if word in KEYWORDS else "ID", word, sl, sc)
            col += j - i
            i = j
            continue
        for op in OPERATORS:
            if src.startswith(op, i):
                if op in ("(", "{"):
                    depth += 1
                elif op in (")", "}"):
                    depth = max(depth - 1, 0)
                if op == "|>" and toks and toks[-1].kind == "NL":
                    toks.pop()  # a line starting with |> continues the last one
                add("OP", op, sl, sc)
                i += len(op)
                col += len(op)
                break
        else:
            raise YupZ0Error(f"I don't know the character {c!r}", line, col)
    add("NL", "\n", line, col)
    add("EOF", None, line, col)
    return toks


ESCAPES = {"n": "\n", "t": "\t", '"': '"', "\\": "\\", "0": "\0", "{": "{", "}": "}"}


def lex_string(src, i, line, col):
    """Reads "..." starting at src[i]. Returns a list of parts:
    ('lit', text) and ('code', source, line, col) for {expr} holes."""
    parts, buf = [], []
    i += 1
    col += 1
    start_line, start_col = line, col - 1
    n = len(src)
    while True:
        if i >= n or src[i] == "\n":
            raise YupZ0Error("this text never ends (missing closing \")", start_line, start_col)
        c = src[i]
        if c == '"':
            i += 1
            col += 1
            break
        if c == "\\":
            if i + 1 >= n or src[i + 1] not in ESCAPES:
                raise YupZ0Error("unknown escape; use \\n \\t \\\" \\\\ \\{ \\}", line, col)
            buf.append(ESCAPES[src[i + 1]])
            i += 2
            col += 2
            continue
        if c == "{":
            if buf:
                parts.append(("lit", "".join(buf)))
                buf = []
            j, d = i + 1, 1
            while j < n and d:
                if src[j] == "{":
                    d += 1
                elif src[j] == "}":
                    d -= 1
                elif src[j] in '"\n':
                    raise YupZ0Error("a {hole} in text must be closed with } on the same line", line, col)
                j += 1
            if d:
                raise YupZ0Error("a {hole} in text is never closed", line, col)
            code = src[i + 1 : j - 1]
            if not code.strip():
                raise YupZ0Error("empty {} in text; write \\{ for a plain brace", line, col)
            parts.append(("code", code, line, col + 1))
            col += j - i
            i = j
            continue
        if c == "}":
            raise YupZ0Error("stray } in text; write \\} for a plain brace", line, col)
        buf.append(c)
        i += 1
        col += 1
    if buf or not parts:
        parts.append(("lit", "".join(buf)))
    return parts, i, line, col


# ---------------------------------------------------------------------------
# Syntax tree
# ---------------------------------------------------------------------------


class Node:
    def __init__(self, kind, tok, **kw):
        self.kind = kind
        self.line = tok.line if tok else 0
        self.col = tok.col if tok else 0
        self.__dict__.update(kw)

    def err(self, msg):
        return YupZ0Error(msg, self.line, self.col)


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


class Parser:
    def __init__(self, toks):
        self.t = toks
        self.p = 0

    # -- helpers --
    def peek(self, k=0):
        return self.t[min(self.p + k, len(self.t) - 1)]

    def at(self, kind, val=None, k=0):
        tk = self.peek(k)
        return tk.kind == kind and (val is None or tk.val == val)

    def at_op(self, val):
        return self.at("OP", val)

    def at_kw(self, val):
        return self.at("KW", val)

    def take(self):
        tk = self.t[self.p]
        self.p += 1
        return tk

    def expect(self, kind, val=None, what=None):
        tk = self.peek()
        if tk.kind != kind or (val is not None and tk.val != val):
            want = what or (repr(val) if val else kind)
            got = "end of line" if tk.kind == "NL" else ("end of file" if tk.kind == "EOF" else repr(tk.val))
            raise YupZ0Error(f"expected {want} but found {got}", tk.line, tk.col)
        return self.take()

    def skip_nl(self):
        while self.at("NL") or self.at_op(";"):
            self.take()

    def peek_past_nl(self):
        k = 0
        while self.peek(k).kind == "NL":
            k += 1
        return k

    # -- program --
    def program(self):
        items = []
        self.skip_nl()
        while not self.at("EOF"):
            if self.at_kw("job"):
                items.append(self.job())
            else:
                items.append(self.stmt())
            self.end_stmt()
            self.skip_nl()
        return items

    def end_stmt(self):
        if self.at("NL") or self.at_op(";") or self.at("EOF") or self.at_op("]"):
            return
        tk = self.peek()
        raise YupZ0Error(f"expected a new line before {tk.val!r}", tk.line, tk.col)

    def job(self):
        kw = self.take()
        name = self.expect("ID", what="a job name")
        self.expect("OP", "(")
        params = []
        if not self.at_op(")"):
            while True:
                pn = self.expect("ID", what="a parameter name")
                self.expect("OP", ":", what="':' and a type (like  n: int)")
                params.append((pn.val, self.type_()))
                if self.at_op(","):
                    self.take()
                    continue
                break
        self.expect("OP", ")")
        ret = "void"
        if self.at_op("->"):
            self.take()
            ret = self.type_()
        body = self.block()
        return Node("job", kw, name=name.val, params=params, ret=ret, body=body)

    def type_(self):
        tk = self.peek()
        if tk.kind == "KW" and tk.val in ("int", "num", "bool", "text"):
            self.take()
            return tk.val
        if self.at_op("{"):
            self.take()
            inner = self.type_()
            if inner not in ("int", "num", "bool"):
                raise YupZ0Error("lists can hold int, num or bool", tk.line, tk.col)
            self.expect("OP", "}")
            return "list:" + inner
        raise YupZ0Error("expected a type: int, num, bool, text or {int}", tk.line, tk.col)

    def block(self):
        open_ = self.expect("OP", "[", what="'[' to start a block")
        stmts = []
        self.skip_nl()
        while not self.at_op("]"):
            if self.at("EOF"):
                raise YupZ0Error("this block is never closed with ]", open_.line, open_.col)
            if self.at_kw("job"):
                tk = self.peek()
                raise YupZ0Error("jobs can only be made at the top level", tk.line, tk.col)
            stmts.append(self.stmt())
            self.end_stmt()
            self.skip_nl()
        self.take()
        return stmts

    # -- statements --
    def stmt(self):
        tk = self.peek()
        if tk.kind == "KW":
            v = tk.val
            if v in ("pin", "box"):
                self.take()
                name = self.expect("ID", what="a name")
                typ = None
                if self.at_op(":"):
                    self.take()
                    typ = self.type_()
                self.expect("OP", "=", what="'='")
                return Node("decl", tk, mut=(v == "box"), name=name.val, typ=typ, value=self.expr())
            if v == "when":
                return self.when()
            if v == "spin":
                self.take()
                cond = None if self.at_op("[") else self.expr()
                return Node("spin", tk, cond=cond, body=self.block())
            if v == "each":
                self.take()
                var = self.expect("ID", what="a loop variable name")
                if self.at_kw("in"):
                    self.take()
                    return Node("each_in", tk, var=var.val, seq=self.expr(), body=self.block())
                self.expect("KW", "over", what="'over' (each i over 0..<10) or 'in' (each x in list)")
                start = self.expr()
                op = self.peek()
                if not (self.at_op("..<") or self.at_op("..=")):
                    raise YupZ0Error("expected ..< (up to, not including) or ..= (up to and including)", op.line, op.col)
                self.take()
                stop = self.expr()
                step = None
                if self.at_kw("by"):
                    self.take()
                    step = self.expr()
                return Node("each_over", tk, var=var.val, start=start, stop=stop,
                            inclusive=(op.val == "..="), step=step, body=self.block())
            if v == "give":
                self.take()
                val = None
                if not (self.at("NL") or self.at_op("]") or self.at_op(";") or self.at("EOF")):
                    val = self.expr()
                return Node("give", tk, value=val)
            if v == "quit":
                self.take()
                return Node("quit", tk)
            if v == "next":
                self.take()
                return Node("next", tk)
            if v == "say":
                self.take()
                args = []
                if not (self.at("NL") or self.at_op("]") or self.at("EOF")):
                    args.append(self.expr())
                    while self.at_op(","):
                        self.take()
                        args.append(self.expr())
                return Node("say", tk, args=args)
            if v == "zone":
                self.take()
                return Node("zone", tk, body=self.block())
        e = self.expr()
        if self.peek().kind == "OP" and self.peek().val in ("=", "+=", "-=", "*=", "/=", "%="):
            op = self.take()
            if e.kind not in ("name", "index"):
                raise YupZ0Error("you can only assign to a name or a list slot (xs@i)", op.line, op.col)
            return Node("assign", op, target=e, op=op.val, value=self.expr())
        return Node("exprstmt", tk, expr=e)

    def when(self):
        tk = self.take()
        arms = [(self.expr(), self.block())]
        other = None
        while True:
            k = self.peek_past_nl()
            if self.peek(k).kind == "KW" and self.peek(k).val == "or" and \
                    self.peek(k + 1).kind == "KW" and self.peek(k + 1).val == "when":
                self.p += k + 2
                arms.append((self.expr(), self.block()))
                continue
            if self.peek(k).kind == "KW" and self.peek(k).val == "otherwise":
                self.p += k + 1
                other = self.block()
            break
        return Node("when", tk, arms=arms, other=other)

    # -- expressions (lowest to highest precedence) --
    def expr(self):
        return self.pipe()

    def pipe(self):
        left = self.or_()
        while self.at_op("|>"):
            tk = self.take()
            right = self.postfix()
            if right.kind == "name":
                left = Node("call", tk, name=right.name, args=[left])
            elif right.kind == "call":
                right.args = [left] + right.args
                left = right
            else:
                raise YupZ0Error("after |> put a job name, like  xs |> size  or  x |> add(2)", tk.line, tk.col)
        return left

    def or_(self):
        left = self.and_()
        while self.at_kw("or") and not self.at("KW", "when", 1):
            tk = self.take()
            left = Node("logic", tk, op="or", left=left, right=self.and_())
        return left

    def and_(self):
        left = self.not_()
        while self.at_kw("and"):
            tk = self.take()
            left = Node("logic", tk, op="and", left=left, right=self.not_())
        return left

    def not_(self):
        if self.at_kw("not"):
            tk = self.take()
            return Node("not", tk, value=self.not_())
        return self.compare()

    def compare(self):
        left = self.add()
        if self.peek().kind == "OP" and self.peek().val in ("==", "!=", "<", "<=", ">", ">="):
            tk = self.take()
            left = Node("bin", tk, op=tk.val, left=left, right=self.add())
            if self.peek().kind == "OP" and self.peek().val in ("==", "!=", "<", "<=", ">", ">="):
                t2 = self.peek()
                raise YupZ0Error("comparisons can't be chained; use  a < b and b < c", t2.line, t2.col)
        return left

    def add(self):
        left = self.mul()
        while self.peek().kind == "OP" and self.peek().val in ("+", "-"):
            tk = self.take()
            left = Node("bin", tk, op=tk.val, left=left, right=self.mul())
        return left

    def mul(self):
        left = self.unary()
        while self.peek().kind == "OP" and self.peek().val in ("*", "/", "%"):
            tk = self.take()
            left = Node("bin", tk, op=tk.val, left=left, right=self.unary())
        return left

    def unary(self):
        if self.at_op("-"):
            tk = self.take()
            return Node("neg", tk, value=self.unary())
        return self.postfix()

    def postfix(self):
        e = self.primary()
        while self.at_op("@"):
            tk = self.take()
            idx = self.primary()
            e = Node("index", tk, seq=e, idx=idx)
        return e

    def primary(self):
        tk = self.peek()
        if tk.kind == "INT":
            self.take()
            return Node("int", tk, value=tk.val)
        if tk.kind == "FLOAT":
            self.take()
            return Node("float", tk, value=tk.val)
        if tk.kind == "STR":
            self.take()
            parts = []
            for p in tk.val:
                if p[0] == "lit":
                    parts.append(p)
                else:
                    sub = Parser(lex(p[1], p[2], p[3]))
                    e = sub.expr()
                    if not sub.at("NL"):
                        b = sub.peek()
                        raise YupZ0Error("unexpected text inside {hole}", b.line, b.col)
                    parts.append(("code", e))
            return Node("str", tk, parts=parts)
        if tk.kind == "KW" and tk.val in ("yes", "no"):
            self.take()
            return Node("bool", tk, value=(tk.val == "yes"))
        if tk.kind == "ID" or (tk.kind == "KW" and tk.val in ("int", "num", "text") and self.at("OP", "(", 1)):
            self.take()
            if self.at_op("("):
                self.take()
                args = []
                if not self.at_op(")"):
                    while True:
                        args.append(self.expr())
                        if self.at_op(","):
                            self.take()
                            continue
                        break
                self.expect("OP", ")")
                return Node("call", tk, name=tk.val, args=args)
            return Node("name", tk, name=tk.val)
        if self.at_op("("):
            self.take()
            e = self.expr()
            self.expect("OP", ")")
            return e
        if self.at_op("{"):
            self.take()
            items = []
            if not self.at_op("}"):
                while True:
                    items.append(self.expr())
                    if self.at_op(","):
                        self.take()
                        if self.at_op("}"):
                            break
                        continue
                    break
            self.expect("OP", "}")
            if not items:
                raise YupZ0Error("an empty list needs a type; use  list(0, 0)  for {int}", tk.line, tk.col)
            return Node("listlit", tk, items=items)
        got = "end of line" if tk.kind == "NL" else repr(tk.val)
        raise YupZ0Error(f"expected a value but found {got}", tk.line, tk.col)


# ---------------------------------------------------------------------------
# Code generation (LLVM IR text)
# ---------------------------------------------------------------------------

LLTY = {"int": "i64", "num": "double", "bool": "i1", "text": "ptr", "void": "void"}
ELEM = {"int": ("i64", 8), "num": ("double", 8), "bool": ("i8", 1)}


def llty(t):
    return "ptr" if t.startswith("list:") else LLTY[t]


def show(t):
    return "{" + t[5:] + "}" if t.startswith("list:") else t


def f64(v):
    return "0x%016X" % struct.unpack("<Q", struct.pack("<d", v))[0]


BUILTINS = {"size", "push", "list", "num", "int", "sqrt", "abs", "min", "max", "arg",
            "text", "ask", "random", "seed"}


class Val:
    __slots__ = ("t", "v")

    def __init__(self, t, v):
        self.t, self.v = t, v


class Var:
    def __init__(self, t, ptr, mut, zone):
        self.t, self.ptr, self.mut, self.zone = t, ptr, mut, zone


class FnState:
    def __init__(self, name, ret):
        self.name, self.ret = name, ret
        self.lines, self.allocas = [], []
        self.n = 0
        self.term = False
        self.scopes = [{}]
        self.zones = []   # stack of mark registers
        self.loops = []   # (continue_label, break_label, zone_depth, info)


class Gen:
    def __init__(self, checks=True):
        self.checks = checks
        self.strings = {}
        self.sigs = {}
        self.out = []
        self.f = None

    # -- low level --
    def tmp(self):
        self.f.n += 1
        return f"%t{self.f.n}"

    def lbl(self, base):
        self.f.n += 1
        return f"{base}.{self.f.n}"

    def emit(self, s):
        if self.f.term:  # code after give/quit/next: put it in a dead block
            self.f.lines.append(f"{self.lbl('dead')}:")
            self.f.term = False
        self.f.lines.append("  " + s)

    def label(self, name):
        self.f.lines.append(f"{name}:")
        self.f.term = False

    def br(self, target):
        if not self.f.term:
            self.f.lines.append(f"  br label %{target}")
        self.f.term = True

    def cbr(self, cond, a, b):
        self.emit(f"br i1 {cond}, label %{a}, label %{b}")
        self.f.term = True

    def string(self, s):
        if s not in self.strings:
            self.strings[s] = f"@.s{len(self.strings)}"
        return self.strings[s]

    def alloca(self, t, name):
        self.f.n += 1
        reg = f"%v.{name}.{self.f.n}"
        self.f.allocas.append(f"  {reg} = alloca {llty(t)}")
        return reg

    def lookup(self, node):
        for sc in reversed(self.f.scopes):
            if node.name in sc:
                return sc[node.name]
        hint = ""
        if node.name in ("true", "false"):
            hint = " (YupZ0 uses yes and no)"
        elif node.name in ("let", "var", "const"):
            hint = " (YupZ0 uses pin for fixed names and box for changeable ones)"
        raise node.err(f"I don't know the name '{node.name}'{hint}")

    def call_rt(self, ret, name, args):
        a = ", ".join(args)
        if ret == "void":
            self.emit(f"call void @{name}({a})")
            return None
        r = self.tmp()
        self.emit(f"{r} = call {ret} @{name}({a})")
        return r

    def say_text(self, ptr):
        self.emit(f"call i32 (ptr, ...) @printf(ptr @.fmt.s, ptr {ptr})")

    # -- top level --
    def program(self, items):
        jobs = [it for it in items if it.kind == "job"]
        main_stmts = [it for it in items if it.kind != "job"]
        for j in jobs:
            if j.name in self.sigs:
                raise j.err(f"job '{j.name}' is made twice")
            if j.name in BUILTINS:
                raise j.err(f"'{j.name}' is a built-in job; pick another name")
            seen = set()
            for pn, _ in j.params:
                if pn in seen:
                    raise j.err(f"parameter '{pn}' appears twice")
                seen.add(pn)
            self.sigs[j.name] = ([t for _, t in j.params], j.ret)
        for j in jobs:
            self.job(j)
        self.main(main_stmts)
        return self.module_text()

    def job(self, j):
        self.f = FnState(j.name, j.ret)
        params = []
        for i, (pn, pt) in enumerate(j.params):
            params.append(f"{llty(pt)} %p{i}")
        for i, (pn, pt) in enumerate(j.params):
            reg = self.alloca(pt, pn)
            self.f.lines.append(f"  store {llty(pt)} %p{i}, ptr {reg}")
            self.f.scopes[0][pn] = Var(pt, reg, False, 0)
        self.block_stmts(j.body)
        if not self.f.term:
            if j.ret == "void":
                self.emit("ret void")
                self.f.term = True
            else:
                raise YupZ0Error(f"job '{j.name}' can reach its end without a give", j.line, j.col)
        body = "\n".join(self.f.allocas + ["  br label %start", "start:"] + self.f.lines)
        self.out.append(f"define internal {llty(j.ret)} @yz.{j.name}({', '.join(params)}) nounwind {{\n"
                        f"entry:\n{body}\n}}\n")

    def main(self, stmts):
        self.f = FnState("(top level)", "main")
        self.f.lines.append("  store i32 %argc, ptr @yz.argc")
        self.f.lines.append("  store ptr %argv, ptr @yz.argv")
        self.block_stmts(stmts)
        if not self.f.term:
            self.emit("ret i32 0")
        body = "\n".join(self.f.allocas + ["  br label %start", "start:"] + self.f.lines)
        self.out.append(f"define i32 @main(i32 %argc, ptr %argv) {{\nentry:\n{body}\n}}\n")

    def block_stmts(self, stmts):
        for s in stmts:
            self.stmt(s)

    def scoped(self, stmts, extra=None):
        self.f.scopes.append(extra or {})
        self.block_stmts(stmts)
        self.f.scopes.pop()

    # -- statements --
    def stmt(self, s):
        k = s.kind
        if k == "decl":
            if s.name in self.f.scopes[-1]:
                raise s.err(f"'{s.name}' is already made in this block")
            if s.name in BUILTINS or s.name in self.sigs:
                raise s.err(f"'{s.name}' is already a job name")
            v = self.expr(s.value, want=s.typ)
            if v.t == "void":
                raise s.value.err("that job gives back nothing, so it can't be stored")
            if s.typ and v.t != s.typ:
                raise s.value.err(f"'{s.name}' is {show(s.typ)} but the value is {show(v.t)}")
            reg = self.alloca(v.t, s.name)
            self.emit(f"store {llty(v.t)} {v.v}, ptr {reg}")
            self.f.scopes[-1][s.name] = Var(v.t, reg, s.mut, len(self.f.zones))
        elif k == "assign":
            self.assign(s)
        elif k == "when":
            self.when(s)
        elif k == "spin":
            self.spin(s)
        elif k == "each_over":
            self.each_over(s)
        elif k == "each_in":
            self.each_in(s)
        elif k == "give":
            self.give(s)
        elif k in ("quit", "next"):
            if not self.f.loops:
                raise s.err(f"'{k}' only works inside a loop (spin or each)")
            cont, brk, zdepth, info = self.f.loops[-1]
            for m in reversed(self.f.zones[zdepth:]):
                self.call_rt("void", "yz.reset", [f"i64 {m}"])
            if k == "quit":
                info["quit"] = True
            self.br(brk if k == "quit" else cont)
        elif k == "say":
            self.say(s)
        elif k == "zone":
            m = self.tmp()
            self.emit(f"{m} = load i64, ptr @yz.trk_len")
            self.f.zones.append(m)
            self.scoped(s.body)
            self.f.zones.pop()
            if not self.f.term:
                self.call_rt("void", "yz.reset", [f"i64 {m}"])
        elif k == "exprstmt":
            e = s.expr
            if e.kind != "call":
                raise s.err("this line computes a value but does nothing with it")
            self.expr(e, stmt=True)
        else:
            raise s.err(f"internal: unknown statement {k}")

    def assign(self, s):
        t = s.target
        if t.kind == "name":
            var = self.lookup(t)
            if not var.mut:
                raise t.err(f"'{t.name}' is a pin (fixed). Make it with box to change it")
            if var.t.startswith("list:") and len(self.f.zones) > var.zone and s.op == "=":
                raise t.err("can't store a new list into a name made outside this zone "
                            "(the list would be freed when the zone ends)")
            v = self.expr(s.value, want=var.t)
            if s.op != "=":
                cur = Val(var.t, self.load(var))
                v = self.arith(s.op[0], cur, v, s)
            if v.t != var.t:
                raise s.value.err(f"'{t.name}' is {show(var.t)} but the value is {show(v.t)}")
            if v.t == "text" and len(self.f.zones) > var.zone and not v.v.startswith("@"):
                raise t.err("can't store new text into a name made outside this zone "
                            "(the text would be freed when the zone ends)")
            self.emit(f"store {llty(v.t)} {v.v}, ptr {var.ptr}")
        else:
            seq = self.expr(t.seq)
            if not seq.t.startswith("list:"):
                raise t.err("only lists can use @")
            et = seq.t[5:]
            slot = self.slot_ptr(seq, t.idx, t)
            v = self.expr(s.value, want=et)
            if s.op != "=":
                cur = Val(et, self.load_slot(et, slot))
                v = self.arith(s.op[0], cur, v, s)
            if v.t != et:
                raise s.value.err(f"this list holds {et} but the value is {show(v.t)}")
            self.store_slot(et, slot, v.v)

    def load(self, var):
        r = self.tmp()
        self.emit(f"{r} = load {llty(var.t)}, ptr {var.ptr}")
        return r

    def when(self, s):
        end = self.lbl("when.end")
        all_term = True
        for cond, body in s.arms:
            c = self.cond(cond)
            then, nxt = self.lbl("when.then"), self.lbl("when.next")
            self.cbr(c, then, nxt)
            self.label(then)
            self.scoped(body)
            if not self.f.term:
                all_term = False
            self.br(end)
            self.label(nxt)
        if s.other is not None:
            self.scoped(s.other)
            if not self.f.term:
                all_term = False
        else:
            all_term = False
        self.br(end)
        self.label(end)
        if all_term:
            self.emit("unreachable")
            self.f.term = True

    def cond(self, node):
        v = self.expr(node)
        if v.t != "bool":
            raise node.err(f"a condition must be yes/no (bool), but this is {show(v.t)}")
        return v.v

    def spin(self, s):
        head, body, end = self.lbl("spin.head"), self.lbl("spin.body"), self.lbl("spin.end")
        info = {"quit": False}
        self.br(head)
        self.label(head)
        if s.cond is not None:
            self.cbr(self.cond(s.cond), body, end)
        else:
            self.br(body)
        self.label(body)
        self.f.loops.append((head, end, len(self.f.zones), info))
        self.scoped(s.body)
        self.f.loops.pop()
        self.br(head)
        self.label(end)
        if s.cond is None and not info["quit"]:
            self.emit("unreachable")
            self.f.term = True

    def each_over(self, s):
        a = self.expr(s.start)
        b = self.expr(s.stop)
        for v, n in ((a, s.start), (b, s.stop)):
            if v.t != "int":
                raise n.err(f"ranges use int, but this is {show(v.t)}")
        step_const = 1
        st = Val("int", "1")
        if s.step is not None:
            sn = s.step
            if sn.kind == "int":
                step_const = sn.value
            elif sn.kind == "neg" and sn.value.kind == "int":
                step_const = -sn.value.value
            else:
                step_const = None
            st = self.expr(sn)
            if st.t != "int":
                raise sn.err("the step after 'by' must be an int")
            if step_const == 0:
                raise sn.err("a step of 0 would loop forever")
        ivar = self.alloca("int", s.var)
        self.emit(f"store i64 {a.v}, ptr {ivar}")
        head, body, cont, end = (self.lbl("each.head"), self.lbl("each.body"),
                                 self.lbl("each.next"), self.lbl("each.end"))
        self.br(head)
        self.label(head)
        i = self.tmp()
        self.emit(f"{i} = load i64, ptr {ivar}")
        up = "sle" if s.inclusive else "slt"
        down = "sge" if s.inclusive else "sgt"
        c = self.tmp()
        if step_const is not None:
            self.emit(f"{c} = icmp {up if step_const > 0 else down} i64 {i}, {b.v}")
        else:
            c1, c2, pos = self.tmp(), self.tmp(), self.tmp()
            self.emit(f"{pos} = icmp sgt i64 {st.v}, 0")
            self.emit(f"{c1} = icmp {up} i64 {i}, {b.v}")
            self.emit(f"{c2} = icmp {down} i64 {i}, {b.v}")
            self.emit(f"{c} = select i1 {pos}, i1 {c1}, i1 {c2}")
        self.cbr(c, body, end)
        self.label(body)
        self.f.loops.append((cont, end, len(self.f.zones), {"quit": False}))
        self.scoped(s.body, {s.var: Var("int", ivar, False, len(self.f.zones))})
        self.f.loops.pop()
        self.br(cont)
        self.label(cont)
        i2, i3 = self.tmp(), self.tmp()
        self.emit(f"{i2} = load i64, ptr {ivar}")
        self.emit(f"{i3} = add i64 {i2}, {st.v}")
        self.emit(f"store i64 {i3}, ptr {ivar}")
        self.br(head)
        self.label(end)

    def each_in(self, s):
        seq = self.expr(s.seq)
        if not seq.t.startswith("list:"):
            raise s.seq.err(f"'each ... in' needs a list, but this is {show(seq.t)}")
        et = seq.t[5:]
        idx = self.alloca("int", "idx")
        xvar = self.alloca(et, s.var)
        self.emit(f"store i64 0, ptr {idx}")
        head, body, cont, end = (self.lbl("in.head"), self.lbl("in.body"),
                                 self.lbl("in.next"), self.lbl("in.end"))
        self.br(head)
        self.label(head)
        i, ln, c = self.tmp(), self.tmp(), self.tmp()
        self.emit(f"{i} = load i64, ptr {idx}")
        lp = self.tmp()
        self.emit(f"{lp} = getelementptr %yz.List, ptr {seq.v}, i32 0, i32 0")
        self.emit(f"{ln} = load i64, ptr {lp}")
        self.emit(f"{c} = icmp slt i64 {i}, {ln}")
        self.cbr(c, body, end)
        self.label(body)
        slot = self.raw_slot(seq.v, et, i)
        x = self.load_slot(et, slot)
        self.emit(f"store {llty(et)} {x}, ptr {xvar}")
        self.f.loops.append((cont, end, len(self.f.zones), {"quit": False}))
        self.scoped(s.body, {s.var: Var(et, xvar, False, len(self.f.zones))})
        self.f.loops.pop()
        self.br(cont)
        self.label(cont)
        i2, i3 = self.tmp(), self.tmp()
        self.emit(f"{i2} = load i64, ptr {idx}")
        self.emit(f"{i3} = add i64 {i2}, 1")
        self.emit(f"store i64 {i3}, ptr {idx}")
        self.br(head)
        self.label(end)

    def give(self, s):
        ret = self.f.ret
        if ret == "main":
            if s.value is not None:
                raise s.err("give at the top level stops the program and takes no value")
            for m in reversed(self.f.zones):
                self.call_rt("void", "yz.reset", [f"i64 {m}"])
            self.emit("ret i32 0")
            self.f.term = True
            return
        if ret == "void":
            if s.value is not None:
                raise s.err(f"job '{self.f.name}' has no '-> type', so give can't carry a value")
            for m in reversed(self.f.zones):
                self.call_rt("void", "yz.reset", [f"i64 {m}"])
            self.emit("ret void")
            self.f.term = True
            return
        if s.value is None:
            raise s.err(f"job '{self.f.name}' must give back a {show(ret)}")
        v = self.expr(s.value, want=ret)
        if v.t != ret:
            raise s.value.err(f"job '{self.f.name}' gives {show(ret)} but this is {show(v.t)}")
        if self.f.zones and ret.startswith("list:"):
            raise s.err("can't give back a list from inside a zone (it is freed when the zone ends)")
        if self.f.zones and ret == "text" and not v.v.startswith("@"):
            raise s.err("can't give back new text from inside a zone (it is freed when the zone ends)")
        for m in reversed(self.f.zones):
            self.call_rt("void", "yz.reset", [f"i64 {m}"])
        self.emit(f"ret {llty(ret)} {v.v}")
        self.f.term = True

    def say(self, s):
        first = True
        for a in s.args:
            if not first:
                self.say_text(self.string(" "))
            first = False
            if a.kind == "str":
                for p in a.parts:
                    if p[0] == "lit":
                        if p[1]:
                            self.say_text(self.string(p[1]))
                    else:
                        self.print_val(self.expr(p[1]), p[1])
            else:
                self.print_val(self.expr(a), a)
        self.say_text(self.string("\n"))

    def print_val(self, v, node):
        t = v.t
        if t == "int":
            self.call_rt("void", "yz.print_int", [f"i64 {v.v}"])
        elif t == "num":
            self.call_rt("void", "yz.print_num", [f"double {v.v}"])
        elif t == "bool":
            r = self.tmp()
            self.emit(f"{r} = select i1 {v.v}, ptr @.yes, ptr @.no")
            self.say_text(r)
        elif t == "text":
            self.say_text(v.v)
        elif t.startswith("list:"):
            self.call_rt("void", f"yz.print_list.{t[5:]}", [f"ptr {v.v}"])
        else:
            raise node.err("that gives back nothing, so there is nothing to say")

    # -- list helpers --
    def raw_slot(self, lst, et, i):
        dp, d, s = self.tmp(), self.tmp(), self.tmp()
        self.emit(f"{dp} = getelementptr %yz.List, ptr {lst}, i32 0, i32 2")
        self.emit(f"{d} = load ptr, ptr {dp}")
        self.emit(f"{s} = getelementptr {ELEM[et][0]}, ptr {d}, i64 {i}")
        return s

    def slot_ptr(self, seq, idx_node, node):
        iv = self.expr(idx_node)
        if iv.t != "int":
            raise idx_node.err(f"a list position must be an int, but this is {show(iv.t)}")
        if self.checks:
            lp, ln, ok = self.tmp(), self.tmp(), self.tmp()
            self.emit(f"{lp} = getelementptr %yz.List, ptr {seq.v}, i32 0, i32 0")
            self.emit(f"{ln} = load i64, ptr {lp}")
            self.emit(f"{ok} = icmp ult i64 {iv.v}, {ln}")
            good, bad = self.lbl("idx.ok"), self.lbl("idx.bad")
            self.emit(f"br i1 {ok}, label %{good}, label %{bad}, !prof !0")
            self.f.term = True
            self.label(bad)
            self.emit(f"call void @yz.oob(i64 {iv.v}, i64 {ln}, i64 {node.line})")
            self.emit("unreachable")
            self.f.term = True
            self.label(good)
        return self.raw_slot(seq.v, seq.t[5:], iv.v)

    def load_slot(self, et, slot):
        r = self.tmp()
        self.emit(f"{r} = load {ELEM[et][0]}, ptr {slot}")
        if et == "bool":
            b = self.tmp()
            self.emit(f"{b} = trunc i8 {r} to i1")
            return b
        return r

    def store_slot(self, et, slot, v):
        if et == "bool":
            z = self.tmp()
            self.emit(f"{z} = zext i1 {v} to i8")
            v = z
        self.emit(f"store {ELEM[et][0]} {v}, ptr {slot}")

    # -- expressions --
    def expr(self, e, want=None, stmt=False):
        k = e.kind
        if k == "int":
            if want == "num":
                return Val("num", f64(float(e.value)))
            return Val("int", str(e.value))
        if k == "float":
            return Val("num", f64(e.value))
        if k == "bool":
            return Val("bool", "true" if e.value else "false")
        if k == "str":
            if not any(p[0] == "code" for p in e.parts):
                return Val("text", self.string(e.parts[0][1] if e.parts else ""))
            acc = None
            for p in e.parts:
                if p[0] == "lit":
                    if not p[1]:
                        continue
                    piece = self.string(p[1])
                else:
                    piece = self.to_text(self.expr(p[1]), p[1]).v
                acc = piece if acc is None else self.call_rt("ptr", "yz.text_join", [f"ptr {acc}", f"ptr {piece}"])
            return Val("text", acc)
        if k == "name":
            var = self.lookup(e)
            return Val(var.t, self.load(var))
        if k == "neg":
            v = self.expr(e.value, want=want)
            r = self.tmp()
            if v.t == "int":
                self.emit(f"{r} = sub i64 0, {v.v}")
            elif v.t == "num":
                self.emit(f"{r} = fneg double {v.v}")
            else:
                raise e.err(f"can't put - in front of {show(v.t)}")
            return Val(v.t, r)
        if k == "not":
            v = self.expr(e.value)
            if v.t != "bool":
                raise e.err(f"'not' needs yes/no, but this is {show(v.t)}")
            r = self.tmp()
            self.emit(f"{r} = xor i1 {v.v}, true")
            return Val("bool", r)
        if k == "logic":
            return self.logic(e)
        if k == "bin":
            if e.left.kind in ("int",) or (e.left.kind == "neg" and e.left.value.kind == "int"):
                r = self.expr(e.right, want=want)
                l = self.expr(e.left, want=r.t)
            else:
                l = self.expr(e.left, want=want)
                r = self.expr(e.right, want=l.t)
            if e.op in ("+", "-", "*", "/", "%"):
                return self.arith(e.op, l, r, e)
            return self.compare(e.op, l, r, e)
        if k == "index":
            seq = self.expr(e.seq)
            if not seq.t.startswith("list:"):
                raise e.err(f"only lists can use @, but this is {show(seq.t)}")
            slot = self.slot_ptr(seq, e.idx, e)
            return Val(seq.t[5:], self.load_slot(seq.t[5:], slot))
        if k == "listlit":
            first = self.expr(e.items[0], want=want[5:] if want and want.startswith("list:") else None)
            et = first.t
            if et not in ELEM:
                raise e.items[0].err("lists can hold int, num or bool")
            vals = [first] + [self.expr(x, want=et) for x in e.items[1:]]
            for v, x in zip(vals, e.items):
                if v.t != et:
                    raise x.err(f"this list holds {et} but this item is {show(v.t)}")
            zero = {"int": "0", "num": "0.0", "bool": "0"}[et]
            lst = self.call_rt("ptr", f"yz.list_new.{et}", [f"i64 {len(vals)}", f"{ELEM[et][0]} {zero}"])
            for i, v in enumerate(vals):
                self.store_slot(et, self.raw_slot(lst, et, str(i)), v.v)
            return Val("list:" + et, lst)
        if k == "call":
            return self.call(e, stmt)
        raise e.err(f"internal: unknown expression {k}")

    def logic(self, e):
        l = self.expr(e.left)
        if l.t != "bool":
            raise e.left.err(f"'{e.op}' needs yes/no on both sides, but this is {show(l.t)}")
        res = self.alloca("bool", "logic")
        self.emit(f"store i1 {l.v}, ptr {res}")
        rhs, end = self.lbl("logic.rhs"), self.lbl("logic.end")
        if e.op == "and":
            self.cbr(l.v, rhs, end)
        else:
            self.cbr(l.v, end, rhs)
        self.label(rhs)
        r = self.expr(e.right)
        if r.t != "bool":
            raise e.right.err(f"'{e.op}' needs yes/no on both sides, but this is {show(r.t)}")
        self.emit(f"store i1 {r.v}, ptr {res}")
        self.br(end)
        self.label(end)
        out = self.tmp()
        self.emit(f"{out} = load i1, ptr {res}")
        return Val("bool", out)

    def arith(self, op, l, r, node):
        if l.t != r.t:
            raise node.err(f"can't mix {show(l.t)} and {show(r.t)} with {op}; "
                           f"convert one with num(...) or int(...)")
        t = l.t
        res = self.tmp()
        if t == "int":
            if op in "/%" and self.checks:
                if not (r.v.isdigit() and r.v != "0"):
                    z = self.tmp()
                    self.emit(f"{z} = icmp eq i64 {r.v}, 0")
                    bad, good = self.lbl("div.zero"), self.lbl("div.ok")
                    self.emit(f"br i1 {z}, label %{bad}, label %{good}, !prof !1")
                    self.f.term = True
                    self.label(bad)
                    self.emit(f"call void @yz.divzero(i64 {node.line})")
                    self.emit("unreachable")
                    self.f.term = True
                    self.label(good)
            ins = {"+": "add", "-": "sub", "*": "mul", "/": "sdiv", "%": "srem"}[op]
            self.emit(f"{res} = {ins} i64 {l.v}, {r.v}")
        elif t == "num":
            ins = {"+": "fadd", "-": "fsub", "*": "fmul", "/": "fdiv", "%": "frem"}[op]
            self.emit(f"{res} = {ins} double {l.v}, {r.v}")
        elif t == "text" and op == "+":
            return Val("text", self.call_rt("ptr", "yz.text_join", [f"ptr {l.v}", f"ptr {r.v}"]))
        else:
            extra = " (text can only be joined with +)" if t == "text" else ""
            raise node.err(f"can't do {op} on {show(t)}{extra}")
        return Val(t, res)

    def compare(self, op, l, r, node):
        if l.t != r.t:
            raise node.err(f"can't compare {show(l.t)} with {show(r.t)}")
        t = l.t
        res = self.tmp()
        if t == "int":
            c = {"==": "eq", "!=": "ne", "<": "slt", "<=": "sle", ">": "sgt", ">=": "sge"}[op]
            self.emit(f"{res} = icmp {c} i64 {l.v}, {r.v}")
        elif t == "num":
            c = {"==": "oeq", "!=": "une", "<": "olt", "<=": "ole", ">": "ogt", ">=": "oge"}[op]
            self.emit(f"{res} = fcmp {c} double {l.v}, {r.v}")
        elif t == "bool" and op in ("==", "!="):
            self.emit(f"{res} = icmp {'eq' if op == '==' else 'ne'} i1 {l.v}, {r.v}")
        elif t == "text":
            d = self.call_rt("i32", "strcmp", [f"ptr {l.v}", f"ptr {r.v}"])
            c = {"==": "eq", "!=": "ne", "<": "slt", "<=": "sle", ">": "sgt", ">=": "sge"}[op]
            self.emit(f"{res} = icmp {c} i32 {d}, 0")
        else:
            raise node.err(f"can't use {op} on {show(t)}")
        return Val("bool", res)

    def call(self, e, stmt):
        name, args = e.name, e.args
        if name in BUILTINS:
            return self.builtin(e, stmt)
        if name not in self.sigs:
            raise e.err(f"I don't know a job called '{name}'")
        ptypes, ret = self.sigs[name]
        if len(args) != len(ptypes):
            raise e.err(f"job '{name}' takes {len(ptypes)} value(s) but got {len(args)}")
        vals = []
        for a, pt in zip(args, ptypes):
            v = self.expr(a, want=pt)
            if v.t != pt:
                raise a.err(f"job '{name}' wants {show(pt)} here but got {show(v.t)}")
            vals.append(f"{llty(pt)} {v.v}")
        r = self.call_rt(llty(ret), f"yz.{name}", vals)
        return Val(ret, r)

    def builtin(self, e, stmt):
        name, args = e.name, e.args

        def need(n):
            if len(args) != n:
                raise e.err(f"{name}(...) takes {n} value(s) but got {len(args)}")

        if name == "size":
            need(1)
            l = self.expr(args[0])
            if l.t == "text":
                return Val("int", self.call_rt("i64", "strlen", [f"ptr {l.v}"]))
            if not l.t.startswith("list:"):
                raise args[0].err(f"size needs a list or text, but this is {show(l.t)}")
            lp, r = self.tmp(), self.tmp()
            self.emit(f"{lp} = getelementptr %yz.List, ptr {l.v}, i32 0, i32 0")
            self.emit(f"{r} = load i64, ptr {lp}")
            return Val("int", r)
        if name == "push":
            need(2)
            l = self.expr(args[0])
            if not l.t.startswith("list:"):
                raise args[0].err(f"push needs a list first, but this is {show(l.t)}")
            et = l.t[5:]
            v = self.expr(args[1], want=et)
            if v.t != et:
                raise args[1].err(f"this list holds {et} but the value is {show(v.t)}")
            val = v.v
            if et == "bool":
                z = self.tmp()
                self.emit(f"{z} = zext i1 {v.v} to i8")
                val = z
            self.call_rt("void", f"yz.push.{et}", [f"ptr {l.v}", f"{ELEM[et][0]} {val}"])
            return Val("void", None)
        if name == "list":
            need(2)
            n = self.expr(args[0])
            if n.t != "int":
                raise args[0].err("list(count, start) needs an int count")
            v = self.expr(args[1])
            if v.t not in ELEM:
                raise args[1].err("lists can hold int, num or bool")
            val = v.v
            if v.t == "bool":
                z = self.tmp()
                self.emit(f"{z} = zext i1 {v.v} to i8")
                val = z
            r = self.call_rt("ptr", f"yz.list_new.{v.t}", [f"i64 {n.v}", f"{ELEM[v.t][0]} {val}"])
            return Val("list:" + v.t, r)
        if name in ("num", "int"):
            need(1)
            v = self.expr(args[0])
            r = self.tmp()
            if v.t == name:
                return v
            if name == "num" and v.t == "int":
                self.emit(f"{r} = sitofp i64 {v.v} to double")
            elif name == "num" and v.t == "bool":
                self.emit(f"{r} = uitofp i1 {v.v} to double")
            elif name == "int" and v.t == "num":
                self.emit(f"{r} = fptosi double {v.v} to i64")
            elif name == "int" and v.t == "bool":
                self.emit(f"{r} = zext i1 {v.v} to i64")
            elif name == "int" and v.t == "text":
                r = self.call_rt("i64", "yz.text_to_int", [f"ptr {v.v}"])
            elif name == "num" and v.t == "text":
                r = self.call_rt("double", "yz.text_to_num", [f"ptr {v.v}"])
            else:
                raise args[0].err(f"can't turn {show(v.t)} into {name}")
            return Val(name, r)
        if name == "sqrt":
            need(1)
            v = self.expr(args[0], want="num")
            if v.t != "num":
                raise args[0].err("sqrt needs a num (use sqrt(num(x)) for an int)")
            return Val("num", self.call_rt("double", "llvm.sqrt.f64", [f"double {v.v}"]))
        if name == "abs":
            need(1)
            v = self.expr(args[0])
            if v.t == "int":
                return Val("int", self.call_rt("i64", "llvm.abs.i64", [f"i64 {v.v}", "i1 false"]))
            if v.t == "num":
                return Val("num", self.call_rt("double", "llvm.fabs.f64", [f"double {v.v}"]))
            raise args[0].err("abs needs an int or num")
        if name in ("min", "max"):
            need(2)
            a = self.expr(args[0])
            b = self.expr(args[1], want=a.t)
            if a.t != b.t or a.t not in ("int", "num"):
                raise e.err(f"{name} needs two ints or two nums")
            if a.t == "int":
                fn = "llvm.smin.i64" if name == "min" else "llvm.smax.i64"
                return Val("int", self.call_rt("i64", fn, [f"i64 {a.v}", f"i64 {b.v}"]))
            fn = "llvm.minnum.f64" if name == "min" else "llvm.maxnum.f64"
            return Val("num", self.call_rt("double", fn, [f"double {a.v}", f"double {b.v}"]))
        if name == "arg":
            need(1)
            v = self.expr(args[0])
            if v.t != "int":
                raise args[0].err("arg(n) needs an int position")
            return Val("int", self.call_rt("i64", "yz.arg", [f"i64 {v.v}"]))
        if name == "text":
            need(1)
            return self.to_text(self.expr(args[0]), args[0])
        if name == "ask":
            if len(args) > 1:
                raise e.err("ask() takes nothing, or one text to show first, like  ask(\"Name? \")")
            if args:
                p = self.expr(args[0])
                if p.t != "text":
                    raise args[0].err(f"ask(...) shows a text first, but this is {show(p.t)}")
                return Val("text", self.call_rt("ptr", "yz.ask_prompt", [f"ptr {p.v}"]))
            return Val("text", self.call_rt("ptr", "yz.ask", []))
        if name == "random":
            need(2)
            lo, hi = self.expr(args[0]), self.expr(args[1])
            for v, n in ((lo, args[0]), (hi, args[1])):
                if v.t != "int":
                    raise n.err(f"random(low, high) needs ints, but this is {show(v.t)}")
            return Val("int", self.call_rt("i64", "yz.random", [f"i64 {lo.v}", f"i64 {hi.v}"]))
        if name == "seed":
            need(1)
            v = self.expr(args[0])
            if v.t != "int":
                raise args[0].err("seed(n) needs an int")
            self.call_rt("void", "yz.seed", [f"i64 {v.v}"])
            return Val("void", None)
        raise e.err(f"internal: builtin {name}")

    def to_text(self, v, node):
        t = v.t
        if t == "text":
            return v
        if t == "int":
            return Val("text", self.call_rt("ptr", "yz.text_int", [f"i64 {v.v}"]))
        if t == "num":
            return Val("text", self.call_rt("ptr", "yz.text_num", [f"double {v.v}"]))
        if t == "bool":
            r = self.tmp()
            self.emit(f"{r} = select i1 {v.v}, ptr @.yes, ptr @.no")
            return Val("text", r)
        if t.startswith("list:"):
            raise node.err("a list can't be turned into text yet; use  say xs  to show it")
        raise node.err("that gives back nothing, so it can't become text")

    # -- module --
    def module_text(self):
        parts = [RUNTIME_HEAD]
        for et, (ll, size) in ELEM.items():
            parts.append(list_runtime(et, ll, size))
        for s, name in self.strings.items():
            data = s.encode("utf-8") + b"\0"
            esc = "".join(chr(b) if 32 <= b < 127 and b not in (34, 92) else "\\%02X" % b for b in data)
            parts.append(f'{name} = private unnamed_addr constant [{len(data)} x i8] c"{esc}"')
        parts.append("")
        parts.extend(self.out)
        parts.append('!0 = !{!"branch_weights", i32 2000, i32 1}')
        parts.append('!1 = !{!"branch_weights", i32 1, i32 2000}')
        return "\n".join(parts) + "\n"


# ---------------------------------------------------------------------------
# Runtime (hand written LLVM IR, linked into every program)
# Only needs these C-library basics: printf, snprintf, malloc, realloc, free,
# exit, strlen, strcmp, strtoll, strtod, getchar, fflush and time.
# ---------------------------------------------------------------------------

RUNTIME_HEAD = r"""
%yz.List = type { i64, i64, ptr }

declare i32 @printf(ptr, ...) nounwind
declare ptr @malloc(i64) nounwind
declare ptr @realloc(ptr, i64) nounwind
declare void @free(ptr) nounwind
declare void @exit(i32) noreturn nounwind
declare i64 @strlen(ptr) nounwind
declare i32 @strcmp(ptr, ptr) nounwind
declare i32 @snprintf(ptr, i64, ptr, ...) nounwind
declare i64 @strtoll(ptr, ptr, i32) nounwind
declare double @strtod(ptr, ptr) nounwind
declare i32 @getchar() nounwind
declare i32 @fflush(ptr) nounwind
declare i64 @time(ptr) nounwind
declare void @llvm.memcpy.p0.p0.i64(ptr, ptr, i64, i1)
declare double @llvm.sqrt.f64(double)
declare double @llvm.fabs.f64(double)
declare double @llvm.trunc.f64(double)
declare i64 @llvm.abs.i64(i64, i1)
declare i64 @llvm.smin.i64(i64, i64)
declare i64 @llvm.smax.i64(i64, i64)
declare double @llvm.minnum.f64(double, double)
declare double @llvm.maxnum.f64(double, double)

@yz.argc = internal global i32 0
@yz.argv = internal global ptr null
@yz.trk = internal global ptr null
@yz.trk_len = internal global i64 0
@yz.trk_cap = internal global i64 0
@yz.rng = internal global i64 0

@.fmt.s = private unnamed_addr constant [3 x i8] c"%s\00"
@.fmt.f1 = private unnamed_addr constant [5 x i8] c"%.1f\00"
@.fmt.g = private unnamed_addr constant [6 x i8] c"%.12g\00"
@.yes = private unnamed_addr constant [4 x i8] c"yes\00"
@.no = private unnamed_addr constant [3 x i8] c"no\00"
@.lb = private unnamed_addr constant [2 x i8] c"{\00"
@.rb = private unnamed_addr constant [2 x i8] c"}\00"
@.comma = private unnamed_addr constant [3 x i8] c", \00"
@.oob1 = private unnamed_addr constant [15 x i8] c"crash on line \00"
@.oob2 = private unnamed_addr constant [10 x i8] c": index \00\00"
@.oob3 = private unnamed_addr constant [33 x i8] c" is outside the list (its size \00\00"
@.oob4 = private unnamed_addr constant [4 x i8] c")\0A\00\00"
@.dz = private unnamed_addr constant [21 x i8] c": divided by zero\0A\00\00\00"
@.oom = private unnamed_addr constant [16 x i8] c"out of memory\0A\00\00"

define internal void @yz.print_int(i64 %v) nounwind {
entry:
  %buf = alloca [24 x i8]
  %endp = getelementptr [24 x i8], ptr %buf, i64 0, i64 23
  store i8 0, ptr %endp
  %neg = icmp slt i64 %v, 0
  %nv = sub i64 0, %v
  %u0 = select i1 %neg, i64 %nv, i64 %v
  br label %loop
loop:
  %u = phi i64 [ %u0, %entry ], [ %q, %loop ]
  %pos = phi i64 [ 23, %entry ], [ %p1, %loop ]
  %q = udiv i64 %u, 10
  %r = urem i64 %u, 10
  %r8 = trunc i64 %r to i8
  %c = add i8 %r8, 48
  %p1 = sub i64 %pos, 1
  %slot = getelementptr [24 x i8], ptr %buf, i64 0, i64 %p1
  store i8 %c, ptr %slot
  %more = icmp ne i64 %q, 0
  br i1 %more, label %loop, label %sign
sign:
  br i1 %neg, label %minus, label %out
minus:
  %p2 = sub i64 %p1, 1
  %slot2 = getelementptr [24 x i8], ptr %buf, i64 0, i64 %p2
  store i8 45, ptr %slot2
  br label %out
out:
  %pf = phi i64 [ %p1, %sign ], [ %p2, %minus ]
  %start = getelementptr [24 x i8], ptr %buf, i64 0, i64 %pf
  call i32 (ptr, ...) @printf(ptr @.fmt.s, ptr %start)
  ret void
}

define internal void @yz.print_num(double %v) nounwind {
entry:
  %t = call double @llvm.trunc.f64(double %v)
  %isint = fcmp oeq double %t, %v
  %a = call double @llvm.fabs.f64(double %v)
  %small = fcmp olt double %a, 0x430C6BF526340000
  %both = and i1 %isint, %small
  br i1 %both, label %whole, label %general
whole:
  call i32 (ptr, ...) @printf(ptr @.fmt.f1, double %v)
  ret void
general:
  call i32 (ptr, ...) @printf(ptr @.fmt.g, double %v)
  ret void
}

define internal void @yz.oob(i64 %i, i64 %n, i64 %line) noreturn nounwind {
entry:
  call i32 (ptr, ...) @printf(ptr @.fmt.s, ptr @.oob1)
  call void @yz.print_int(i64 %line)
  call i32 (ptr, ...) @printf(ptr @.fmt.s, ptr @.oob2)
  call void @yz.print_int(i64 %i)
  call i32 (ptr, ...) @printf(ptr @.fmt.s, ptr @.oob3)
  call void @yz.print_int(i64 %n)
  call i32 (ptr, ...) @printf(ptr @.fmt.s, ptr @.oob4)
  call void @exit(i32 1)
  unreachable
}

define internal void @yz.divzero(i64 %line) noreturn nounwind {
entry:
  call i32 (ptr, ...) @printf(ptr @.fmt.s, ptr @.oob1)
  call void @yz.print_int(i64 %line)
  call i32 (ptr, ...) @printf(ptr @.fmt.s, ptr @.dz)
  call void @exit(i32 1)
  unreachable
}

define internal ptr @yz.alloc(i64 %bytes) nounwind {
entry:
  %p = call ptr @malloc(i64 %bytes)
  %bad = icmp eq ptr %p, null
  br i1 %bad, label %oom, label %ok
oom:
  call i32 (ptr, ...) @printf(ptr @.fmt.s, ptr @.oom)
  call void @exit(i32 1)
  unreachable
ok:
  ret ptr %p
}

define internal void @yz.track(ptr %p) nounwind {
entry:
  %len = load i64, ptr @yz.trk_len
  %cap = load i64, ptr @yz.trk_cap
  %full = icmp eq i64 %len, %cap
  br i1 %full, label %grow, label %put
grow:
  %z = icmp eq i64 %cap, 0
  %c2 = shl i64 %cap, 1
  %nc = select i1 %z, i64 64, i64 %c2
  %old = load ptr, ptr @yz.trk
  %bytes = shl i64 %nc, 3
  %new = call ptr @realloc(ptr %old, i64 %bytes)
  store ptr %new, ptr @yz.trk
  store i64 %nc, ptr @yz.trk_cap
  br label %put
put:
  %arr = load ptr, ptr @yz.trk
  %slot = getelementptr ptr, ptr %arr, i64 %len
  store ptr %p, ptr %slot
  %l1 = add i64 %len, 1
  store i64 %l1, ptr @yz.trk_len
  ret void
}

define internal void @yz.reset(i64 %m) nounwind {
entry:
  br label %loop
loop:
  %len = load i64, ptr @yz.trk_len
  %more = icmp sgt i64 %len, %m
  br i1 %more, label %body, label %done
body:
  %i = sub i64 %len, 1
  %arr = load ptr, ptr @yz.trk
  %s = getelementptr ptr, ptr %arr, i64 %i
  %h = load ptr, ptr %s
  %dp = getelementptr %yz.List, ptr %h, i32 0, i32 2
  %d = load ptr, ptr %dp
  call void @free(ptr %d)
  call void @free(ptr %h)
  store i64 %i, ptr @yz.trk_len
  br label %loop
done:
  ret void
}

define internal ptr @yz.text_alloc(i64 %n) nounwind {
entry:
  %h = call ptr @yz.alloc(i64 24)
  %n1 = add i64 %n, 1
  %d = call ptr @yz.alloc(i64 %n1)
  %lp = getelementptr %yz.List, ptr %h, i32 0, i32 0
  store i64 %n, ptr %lp
  %cp = getelementptr %yz.List, ptr %h, i32 0, i32 1
  store i64 %n1, ptr %cp
  %dp = getelementptr %yz.List, ptr %h, i32 0, i32 2
  store ptr %d, ptr %dp
  %e = getelementptr i8, ptr %d, i64 %n
  store i8 0, ptr %e
  call void @yz.track(ptr %h)
  ret ptr %d
}

define internal ptr @yz.text_copy(ptr %src, i64 %n) nounwind {
entry:
  %d = call ptr @yz.text_alloc(i64 %n)
  call void @llvm.memcpy.p0.p0.i64(ptr %d, ptr %src, i64 %n, i1 false)
  ret ptr %d
}

define internal ptr @yz.text_join(ptr %a, ptr %b) nounwind {
entry:
  %la = call i64 @strlen(ptr %a)
  %lb = call i64 @strlen(ptr %b)
  %n = add i64 %la, %lb
  %d = call ptr @yz.text_alloc(i64 %n)
  call void @llvm.memcpy.p0.p0.i64(ptr %d, ptr %a, i64 %la, i1 false)
  %d2 = getelementptr i8, ptr %d, i64 %la
  call void @llvm.memcpy.p0.p0.i64(ptr %d2, ptr %b, i64 %lb, i1 false)
  ret ptr %d
}

define internal ptr @yz.text_int(i64 %v) nounwind {
entry:
  %buf = alloca [24 x i8]
  %neg = icmp slt i64 %v, 0
  %nv = sub i64 0, %v
  %u0 = select i1 %neg, i64 %nv, i64 %v
  br label %loop
loop:
  %u = phi i64 [ %u0, %entry ], [ %q, %loop ]
  %pos = phi i64 [ 23, %entry ], [ %p1, %loop ]
  %q = udiv i64 %u, 10
  %r = urem i64 %u, 10
  %r8 = trunc i64 %r to i8
  %c = add i8 %r8, 48
  %p1 = sub i64 %pos, 1
  %slot = getelementptr [24 x i8], ptr %buf, i64 0, i64 %p1
  store i8 %c, ptr %slot
  %more = icmp ne i64 %q, 0
  br i1 %more, label %loop, label %sign
sign:
  br i1 %neg, label %minus, label %out
minus:
  %p2 = sub i64 %p1, 1
  %slot2 = getelementptr [24 x i8], ptr %buf, i64 0, i64 %p2
  store i8 45, ptr %slot2
  br label %out
out:
  %pf = phi i64 [ %p1, %sign ], [ %p2, %minus ]
  %start = getelementptr [24 x i8], ptr %buf, i64 0, i64 %pf
  %len = sub i64 23, %pf
  %res = call ptr @yz.text_copy(ptr %start, i64 %len)
  ret ptr %res
}

define internal ptr @yz.text_num(double %v) nounwind {
entry:
  %buf = alloca [48 x i8]
  %t = call double @llvm.trunc.f64(double %v)
  %isint = fcmp oeq double %t, %v
  %a = call double @llvm.fabs.f64(double %v)
  %small = fcmp olt double %a, 0x430C6BF526340000
  %both = and i1 %isint, %small
  %fmt = select i1 %both, ptr @.fmt.f1, ptr @.fmt.g
  %n32 = call i32 (ptr, i64, ptr, ...) @snprintf(ptr %buf, i64 48, ptr %fmt, double %v)
  %n = sext i32 %n32 to i64
  %res = call ptr @yz.text_copy(ptr %buf, i64 %n)
  ret ptr %res
}

define internal i64 @yz.text_to_int(ptr %s) nounwind {
entry:
  %r = call i64 @strtoll(ptr %s, ptr null, i32 10)
  ret i64 %r
}

define internal double @yz.text_to_num(ptr %s) nounwind {
entry:
  %r = call double @strtod(ptr %s, ptr null)
  ret double %r
}

define internal ptr @yz.ask() nounwind {
entry:
  %bufp = alloca ptr
  %lenp = alloca i64
  %capp = alloca i64
  call i32 @fflush(ptr null)
  %b0 = call ptr @yz.alloc(i64 64)
  store ptr %b0, ptr %bufp
  store i64 0, ptr %lenp
  store i64 64, ptr %capp
  br label %loop
loop:
  %c = call i32 @getchar()
  %eof = icmp slt i32 %c, 0
  %nl = icmp eq i32 %c, 10
  br i1 %eof, label %ended, label %notend
ended:
  %got = load i64, ptr %lenp
  %none = icmp eq i64 %got, 0
  br i1 %none, label %quitprog, label %done
quitprog:
  call void @exit(i32 0)
  unreachable
notend:
  br i1 %nl, label %done, label %check
check:
  %cr = icmp eq i32 %c, 13
  br i1 %cr, label %loop, label %room
room:
  %len = load i64, ptr %lenp
  %cap = load i64, ptr %capp
  %full = icmp eq i64 %len, %cap
  br i1 %full, label %grow, label %put
grow:
  %nc = shl i64 %cap, 1
  %old = load ptr, ptr %bufp
  %new = call ptr @realloc(ptr %old, i64 %nc)
  %bad = icmp eq ptr %new, null
  br i1 %bad, label %oom, label %grown
oom:
  call i32 (ptr, ...) @printf(ptr @.fmt.s, ptr @.oom)
  call void @exit(i32 1)
  unreachable
grown:
  store ptr %new, ptr %bufp
  store i64 %nc, ptr %capp
  br label %put
put:
  %buf = load ptr, ptr %bufp
  %l2 = load i64, ptr %lenp
  %slot = getelementptr i8, ptr %buf, i64 %l2
  %c8 = trunc i32 %c to i8
  store i8 %c8, ptr %slot
  %l3 = add i64 %l2, 1
  store i64 %l3, ptr %lenp
  br label %loop
done:
  %fb = load ptr, ptr %bufp
  %fl = load i64, ptr %lenp
  %res = call ptr @yz.text_copy(ptr %fb, i64 %fl)
  call void @free(ptr %fb)
  ret ptr %res
}

define internal ptr @yz.ask_prompt(ptr %p) nounwind {
entry:
  call i32 (ptr, ...) @printf(ptr @.fmt.s, ptr %p)
  %r = call ptr @yz.ask()
  ret ptr %r
}

define internal i64 @yz.mix(i64 %x) nounwind {
entry:
  %z0 = add i64 %x, -7046029254386353131
  %s1 = lshr i64 %z0, 30
  %x1 = xor i64 %z0, %s1
  %z1 = mul i64 %x1, -4658895280553007687
  %s2 = lshr i64 %z1, 27
  %x2 = xor i64 %z1, %s2
  %z2 = mul i64 %x2, -7723592293110705685
  %s3 = lshr i64 %z2, 31
  %z3 = xor i64 %z2, %s3
  %zero = icmp eq i64 %z3, 0
  %r = select i1 %zero, i64 1, i64 %z3
  ret i64 %r
}

define internal void @yz.seed(i64 %n) nounwind {
entry:
  %s = call i64 @yz.mix(i64 %n)
  store i64 %s, ptr @yz.rng
  ret void
}

define internal i64 @yz.random(i64 %lo0, i64 %hi0) nounwind {
entry:
  %st0 = load i64, ptr @yz.rng
  %unset = icmp eq i64 %st0, 0
  br i1 %unset, label %auto, label %go
auto:
  %stackvar = alloca i8
  %a1 = ptrtoint ptr %stackvar to i64
  %hp = call ptr @malloc(i64 16)
  %a2 = ptrtoint ptr %hp to i64
  call void @free(ptr %hp)
  %tm = call i64 @time(ptr null)
  %m1 = mul i64 %a2, 31
  %k1 = xor i64 %a1, %m1
  %k2 = shl i64 %tm, 20
  %k3 = xor i64 %k1, %k2
  %k4 = xor i64 %k3, %tm
  %seeded = call i64 @yz.mix(i64 %k4)
  br label %go
go:
  %x0 = phi i64 [ %st0, %entry ], [ %seeded, %auto ]
  %sa = lshr i64 %x0, 12
  %xa = xor i64 %x0, %sa
  %sb = shl i64 %xa, 25
  %xb = xor i64 %xa, %sb
  %sc = lshr i64 %xb, 27
  %xc = xor i64 %xb, %sc
  store i64 %xc, ptr @yz.rng
  %r = mul i64 %xc, 2685821657736338717
  %swap = icmp sgt i64 %lo0, %hi0
  %lo = select i1 %swap, i64 %hi0, i64 %lo0
  %hi = select i1 %swap, i64 %lo0, i64 %hi0
  %d = sub i64 %hi, %lo
  %span = add i64 %d, 1
  %full = icmp eq i64 %span, 0
  br i1 %full, label %any, label %ranged
any:
  ret i64 %r
ranged:
  %m = urem i64 %r, %span
  %out = add i64 %lo, %m
  ret i64 %out
}

define internal i64 @yz.arg(i64 %i) nounwind {
entry:
  %argc32 = load i32, ptr @yz.argc
  %argc = sext i32 %argc32 to i64
  %in = icmp ult i64 %i, %argc
  br i1 %in, label %yes, label %no
yes:
  %argv = load ptr, ptr @yz.argv
  %pp = getelementptr ptr, ptr %argv, i64 %i
  %s = load ptr, ptr %pp
  %c0 = load i8, ptr %s
  %isneg = icmp eq i8 %c0, 45
  %s1 = getelementptr i8, ptr %s, i64 1
  %st = select i1 %isneg, ptr %s1, ptr %s
  br label %loop
loop:
  %p = phi ptr [ %st, %yes ], [ %pn, %digit ]
  %acc = phi i64 [ 0, %yes ], [ %acc2, %digit ]
  %ch = load i8, ptr %p
  %d8 = sub i8 %ch, 48
  %isd = icmp ult i8 %d8, 10
  br i1 %isd, label %digit, label %end
digit:
  %d = zext i8 %d8 to i64
  %m10 = mul i64 %acc, 10
  %acc2 = add i64 %m10, %d
  %pn = getelementptr i8, ptr %p, i64 1
  br label %loop
end:
  %negv = sub i64 0, %acc
  %res = select i1 %isneg, i64 %negv, i64 %acc
  ret i64 %res
no:
  ret i64 0
}
"""


def list_runtime(et, ll, size):
    fmt = {
        "int": "  call void @yz.print_int(i64 %v)",
        "num": "  call void @yz.print_num(double %v)",
        "bool": "  %b = icmp ne i8 %v, 0\n  %t = select i1 %b, ptr @.yes, ptr @.no\n"
                "  call i32 (ptr, ...) @printf(ptr @.fmt.s, ptr %t)",
    }[et]
    return f"""
define internal ptr @yz.list_new.{et}(i64 %n, {ll} %init) nounwind {{
entry:
  %neg = icmp slt i64 %n, 0
  %n0 = select i1 %neg, i64 0, i64 %n
  %h = call ptr @yz.alloc(i64 24)
  %small = icmp slt i64 %n0, 4
  %cap = select i1 %small, i64 4, i64 %n0
  %bytes = mul i64 %cap, {size}
  %d = call ptr @yz.alloc(i64 %bytes)
  %lp = getelementptr %yz.List, ptr %h, i32 0, i32 0
  store i64 %n0, ptr %lp
  %cp = getelementptr %yz.List, ptr %h, i32 0, i32 1
  store i64 %cap, ptr %cp
  %dp = getelementptr %yz.List, ptr %h, i32 0, i32 2
  store ptr %d, ptr %dp
  br label %loop
loop:
  %i = phi i64 [ 0, %entry ], [ %i1, %body ]
  %done = icmp sge i64 %i, %n0
  br i1 %done, label %end, label %body
body:
  %s = getelementptr {ll}, ptr %d, i64 %i
  store {ll} %init, ptr %s
  %i1 = add i64 %i, 1
  br label %loop
end:
  call void @yz.track(ptr %h)
  ret ptr %h
}}

define internal void @yz.push.{et}(ptr %l, {ll} %v) nounwind {{
entry:
  %lp = getelementptr %yz.List, ptr %l, i32 0, i32 0
  %len = load i64, ptr %lp
  %cp = getelementptr %yz.List, ptr %l, i32 0, i32 1
  %cap = load i64, ptr %cp
  %dp = getelementptr %yz.List, ptr %l, i32 0, i32 2
  %full = icmp eq i64 %len, %cap
  br i1 %full, label %grow, label %put, !prof !1
grow:
  %nc = shl i64 %cap, 1
  %d0 = load ptr, ptr %dp
  %bytes = mul i64 %nc, {size}
  %d1 = call ptr @realloc(ptr %d0, i64 %bytes)
  %bad = icmp eq ptr %d1, null
  br i1 %bad, label %oom, label %grown
oom:
  call i32 (ptr, ...) @printf(ptr @.fmt.s, ptr @.oom)
  call void @exit(i32 1)
  unreachable
grown:
  store ptr %d1, ptr %dp
  store i64 %nc, ptr %cp
  br label %put
put:
  %d = load ptr, ptr %dp
  %s = getelementptr {ll}, ptr %d, i64 %len
  store {ll} %v, ptr %s
  %l1 = add i64 %len, 1
  store i64 %l1, ptr %lp
  ret void
}}

define internal void @yz.print_list.{et}(ptr %l) nounwind {{
entry:
  call i32 (ptr, ...) @printf(ptr @.fmt.s, ptr @.lb)
  %lp = getelementptr %yz.List, ptr %l, i32 0, i32 0
  %len = load i64, ptr %lp
  %dp = getelementptr %yz.List, ptr %l, i32 0, i32 2
  %d = load ptr, ptr %dp
  br label %loop
loop:
  %i = phi i64 [ 0, %entry ], [ %i1, %val ]
  %done = icmp sge i64 %i, %len
  br i1 %done, label %end, label %body
body:
  %first = icmp eq i64 %i, 0
  br i1 %first, label %val, label %sep
sep:
  call i32 (ptr, ...) @printf(ptr @.fmt.s, ptr @.comma)
  br label %val
val:
  %s = getelementptr {ll}, ptr %d, i64 %i
  %v = load {ll}, ptr %s
{fmt}
  %i1 = add i64 %i, 1
  br label %loop
end:
  call i32 (ptr, ...) @printf(ptr @.fmt.s, ptr @.rb)
  ret void
}}
"""


# ---------------------------------------------------------------------------
# Driver: optimize, emit machine code, link
# ---------------------------------------------------------------------------


def find_linker(target_windows):
    """Returns a command prefix that can link an object file with a C runtime."""
    try:
        import ziglang  # noqa: F401  (pip install ziglang)
        cmd = [sys.executable, "-m", "ziglang", "cc"]
        if target_windows and sys.platform != "win32":
            cmd += ["-target", "x86_64-windows-gnu"]
        return cmd, "zig"
    except ImportError:
        pass
    for cc in ("clang", "gcc", "cc"):
        p = shutil.which(cc)
        if p:
            return [p], cc
    return None, None


def compile_file(path, out=None, run=False, checks=True, emit_ir=False, portable=False,
                 windows=False, quiet=False, run_args=()):
    with open(path, encoding="utf-8") as fh:
        src = fh.read()
    try:
        ast = Parser(lex(src)).program()
        ir = Gen(checks=checks).program(ast)
    except YupZ0Error as e:
        print(e.pretty(src, path), file=sys.stderr)
        return 1

    try:
        import llvmlite.binding as llvm
    except ImportError:
        print("yzc needs llvmlite:  python -m pip install llvmlite ziglang", file=sys.stderr)
        return 1
    try:  # older llvmlite versions need this, newer ones do it automatically
        llvm.initialize()
    except Exception:
        pass
    llvm.initialize_native_target()
    llvm.initialize_native_asmprinter()

    to_windows = windows or sys.platform == "win32"
    if to_windows:
        triple = "x86_64-pc-windows-gnu"
    else:
        triple = llvm.get_process_triple()
    target = llvm.Target.from_triple(triple)
    if portable or (windows and sys.platform != "win32"):
        cpu, feats = "x86-64-v2", ""
    else:
        cpu, feats = llvm.get_host_cpu_name(), llvm.get_host_cpu_features().flatten()
    tm = target.create_target_machine(cpu=cpu, features=feats, opt=3, reloc="pic", codemodel="default")

    ir = f'target triple = "{triple}"\ntarget datalayout = "{tm.target_data}"\n' + ir
    base = os.path.splitext(path)[0]
    if emit_ir:
        with open(base + ".ll", "w", encoding="utf-8") as fh:
            fh.write(ir)
    try:
        mod = llvm.parse_assembly(ir)
        mod.verify()
    except RuntimeError as e:
        print("internal compiler error (bad LLVM IR):\n" + str(e), file=sys.stderr)
        return 2

    pto = llvm.create_pipeline_tuning_options(speed_level=3)
    pto.loop_vectorization = True
    pto.slp_vectorization = True
    pto.loop_unrolling = True
    pb = llvm.create_pass_builder(tm, pto)
    pb.getModulePassManager().run(mod, pb)
    if emit_ir:
        with open(base + ".opt.ll", "w", encoding="utf-8") as fh:
            fh.write(str(mod))

    obj_path = base + (".obj" if to_windows else ".o")
    with open(obj_path, "wb") as fh:
        fh.write(tm.emit_object(mod))

    exe = out or (base + (".exe" if to_windows else ""))
    linker, lname = find_linker(windows)
    if not linker:
        print("no linker found: run  python -m pip install ziglang", file=sys.stderr)
        return 1
    cmd = linker + [obj_path, "-o", exe]
    if not to_windows:
        cmd += ["-lm"]  # fmod (used by % on num) lives in libm on Linux
    res = subprocess.run(cmd, capture_output=True, text=True)
    try:
        os.remove(obj_path)
    except OSError:
        pass
    if res.returncode != 0:
        print(f"linking failed ({lname}):\n{res.stdout}{res.stderr}", file=sys.stderr)
        return 1
    for junk in (exe + ".pdb", os.path.splitext(exe)[0] + ".pdb", os.path.splitext(exe)[0] + ".lib"):
        if junk != exe and os.path.exists(junk) and windows and sys.platform != "win32":
            os.remove(junk)
    if not quiet:
        print(f"built {exe}  (linker: {lname}, cpu: {cpu}, checks: {'on' if checks else 'off'})",
              file=sys.stderr)
    if run:
        return subprocess.run([os.path.abspath(exe), *run_args]).returncode
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="yzc", description="YupZ0 compiler " + VERSION)
    ap.add_argument("file", help="the .yz file to build")
    ap.add_argument("-o", "--out", help="name of the program to make")
    ap.add_argument("--run", action="store_true", help="run it after building")
    ap.add_argument("--fast", action="store_true", help="turn off safety checks (list bounds, divide by zero)")
    ap.add_argument("--emit-ir", action="store_true", help="also write the LLVM IR (.ll) files")
    ap.add_argument("--portable", action="store_true", help="make code that runs on any modern x86-64 CPU")
    ap.add_argument("--windows", action="store_true", help="cross-build a Windows .exe (needs zig)")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("args", nargs="*", help="values passed to the program with --run (read with arg(1)...)")
    a = ap.parse_args(argv)
    return compile_file(a.file, a.out, a.run, not a.fast, a.emit_ir, a.portable, a.windows, a.quiet, a.args)


if __name__ == "__main__":
    sys.exit(main())
