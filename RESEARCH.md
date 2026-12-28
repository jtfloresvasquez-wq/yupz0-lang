# How the big languages trade speed, syntax and memory

Short version: the fastest languages are fast for the same four reasons, and none of them is magic syntax.

1. **Types are known before the program runs (static types).** The compiler knows `x` is a 64-bit whole number, so `x + 1` becomes one CPU instruction. Python has to check what `x` is every single time.
2. **No garbage collector, or a very cheap memory model.** C frees memory by hand, Rust frees it when its owner goes away, Zig hands you arenas. None of them pause to scan memory.
3. **Native machine code with a strong optimizer.** C (clang), C++, Rust, Zig and Swift all feed LLVM or a similar backend that inlines, unrolls and vectorizes loops.
4. **Zero-cost abstractions.** Nice features (generics, iterators, ranges) compile away to the same code you'd write by hand.

| Language | Look | How it runs | Memory | Speed class |
|---|---|---|---|---|
| C (1972) | braces, `;`, types first | compiled to machine code | manual `malloc`/`free` | fastest tier |
| C++ (1985) | C plus classes, templates | compiled | manual + RAII destructors | fastest tier |
| Rust (2015) | braces, `fn`, `let mut` | compiled via LLVM | ownership/borrowing, no GC | fastest tier |
| Zig (2016) | braces, `const`/`var` | compiled via LLVM (own backend in progress) | explicit allocators, arenas | fastest tier |
| Go (2009) | braces, `:=` | compiled, own backend | garbage collector (short pauses) | fast, about 1.5-3x C |
| Haskell (1990) | math-like, no braces | compiled (GHC) | garbage collector, lazy | fast-ish, varies a lot |
| Lisp (1958) | `(everything in parentheses)` | interpreted or compiled | garbage collector | varies widely |
| Python (1991) | indentation, no types | interpreted bytecode | ref counting + GC | about 30-100x slower than C |
| APL (1966) | one-symbol operators like `⍴ ⍳ +/` | interpreted, works on whole arrays | managed | fast on arrays, slow on loops |
| Forth (1970) | `2 3 + .` (stack, backwards) | tiny interpreter or compiled | manual | small and quick, not top tier |

The speed numbers above are general knowledge, not measured here. What I did measure is in `bench/results.md`.

## Where the first language came from

The first programs were raw machine code: numbers set with switches or punched cards. Next came assembly, where short words like `ADD` stood in for those numbers. Grace Hopper's A-0 (1952) and FORTRAN (1957) were the first big step to writing closer to English.

Every new language is bootstrapped the same way: its first compiler is written in an older language, then later rewritten in itself. C's first compiler was written in assembly and B. Rust's first compiler was written in OCaml. YupZ0's first compiler is written in Python and hands its output to LLVM, the same toolkit Rust, Swift and clang use.

## The honest part about "faster than anything"

No language can be much faster than C, Rust or Zig, because they already turn into the CPU's own instructions and there's nothing below that except hand-tuned assembly. The realistic goal is to **tie** them, and YupZ0 does (see `bench/results.md`). Beating them by a lot would take a new idea like automatic multi-core or GPU code, which is a much later step.
