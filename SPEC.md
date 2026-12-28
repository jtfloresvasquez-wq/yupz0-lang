# YupZ0 language spec, v0.3

Files end in `.yz`, and the compiler is `yzc`. This is a full redesign of YupZ0: v0.1 looked like Python and compiled through C++, and this version has its own syntax and compiles straight to machine code.

## Goals

- Tie C's speed: static types, no garbage collector, native code through LLVM at -O3.
- Read clearly to a beginner: words over symbols, and no hidden conversions.
- Safe by default: list positions and division by zero are checked. `--fast` removes the checks.
- Look like itself: square-bracket blocks, curly-brace lists, `@` for positions, and `pin`/`box` instead of let/var.

## What's borrowed and what's new

| Idea | Where it's from | YupZ0's take |
|---|---|---|
| Static types, LLVM backend | C, Rust, Zig | same approach |
| Immutable by default | Rust | `pin` (fixed) vs `box` (changeable) |
| Pipe operator | F#, Elixir | `xs \|> size`, `x \|> add(1)` |
| Ranges | Rust, Swift | `0..<n`, `1..=n`, `by -2` |
| Arena memory | Zig, Cyclone | `zone [ ... ]` blocks |
| Text holes | Python f-strings, Swift | `say "fib = {fib(10)}"` |
| Blocks in `[ ]`, lists in `{ }`, `@` for a position | new | |
| `when / or when / otherwise`, `spin`, `each ... over`, `give`, `quit`, `next`, `say` | new keywords | |

## A taste

```
~~ notes start with ~~
job fib(n: int) -> int [
    when n < 2 [ give n ]
    give fib(n - 1) + fib(n - 2)
]

pin nums = {3, 1, 4, 1, 5}
box total = 0
each x in nums [ total += x ]
say "total {total}, fib(30) = {fib(30)}, size {nums |> size}"
```

## Names and values

| Form | Meaning |
|---|---|
| `pin x = 5` | fixed name. `x = 6` later is a compile error |
| `box y = 0` | changeable name. `y = 1`, `y += 2` are allowed |
| `pin z: num = 3` | optional type. The int literal 3 becomes 3.0 |
| `xs@i` | the value at position i (starting at 0) |
| `xs@i = v` | change position i. Works on a `pin` list too, because pin fixes the name, not the contents |

## Types

| Type | What it is | Machine type |
|---|---|---|
| `int` | whole number, -9.2e18 to 9.2e18, wraps on overflow | i64 |
| `num` | decimal number | f64 (double) |
| `bool` | `yes` or `no` | i1 (1 byte in lists) |
| `text` | text like `"hi"`, joined with `+` | pointer to bytes ending in 0 |
| `{int}`, `{num}`, `{bool}` | growable list | pointer to {length, capacity, data} |

There are no hidden conversions. `x + 1.5` with an int `x` is an error, so you write `num(x) + 1.5`. The one convenience is that a bare number like `2` next to a `num` becomes `2.0`.

## Statements

```
when cond [ ... ] or when cond [ ... ] otherwise [ ... ]   ~~ if / else if / else
spin cond [ ... ]                                          ~~ while
spin [ ... ]                                               ~~ loop forever (use quit)
each i over a..<b [ ... ]         ~~ a up to b, not including b
each i over a..=b by s [ ... ]    ~~ including b, step s (can be negative)
each x in xs [ ... ]              ~~ every value in a list
quit                              ~~ leave the loop (break)
next                              ~~ go to the next round (continue)
give value                        ~~ return from a job
say a, b, "text {expr}"           ~~ print, separated by spaces, then a new line
zone [ ... ]                      ~~ free every list made inside when the block ends
```

## Jobs (functions)

```
job name(a: int, b: num) -> num [ ... give ... ]
job hello(who: text) [ say "hi {who}" ]      ~~ no "-> type" means it gives nothing
```

- Jobs can be used before they're written.
- A job that promises a value must `give` on every path, and the compiler checks this.
- `x |> f(y)` is the same as `f(x, y)`.

## Text (new in v0.3)

```
pin full = "Yup" + "Z0"                 ~~ join with +
pin line = "{full} has {size(full)} letters"   ~~ {holes} work anywhere, not only in say
box stars = ""
stars += "*"                            ~~ += joins too
when full == "YupZ0" [ say "same" ]     ~~ == != < <= > >= (alphabetical order)
pin t = text(42)                        ~~ int, num or yes/no to text
pin n = int("123")                      ~~ text to int; not a number gives 0
pin x = num("2.5")                      ~~ text to num
```

- `size(t)` gives the number of bytes in a text.
- A list can't go into a text hole yet. Use `say xs` to show a list.
- New text lives until the program ends, unless it's made inside a `zone`. In a loop that builds a lot of text, put the loop body in a zone (in a test, 200,000 rounds took 11 MB with a zone and 1 GB without).

## Keyboard input and random numbers (new in v0.3)

```
pin name = ask("Your name? ")     ~~ shows the text, waits for a line, gives it back without the Enter
pin line = ask()                  ~~ the same with nothing shown first
pin roll = random(1, 6)           ~~ a whole number from 1 to 6, both ends included
seed(7)                           ~~ makes random give the same numbers every run (for testing)
```

- If the input runs out (Ctrl+Z then Enter on Windows, Ctrl+D on Linux, or the end of a file piped in), `ask` ends the program quietly.
- Without `seed`, random numbers start from the time and memory layout, so each run differs. They're fine for games but not for passwords or anything secret.

## Built-in jobs

`size(xs or t)`, `push(xs, v)`, `list(count, start)`, `num(x)`, `int(x)`, `text(x)`, `sqrt(x)`, `abs(x)`, `min(a, b)`, `max(a, b)`, `arg(n)` (whole number from the command line, 0 if missing), `ask()`, `ask(prompt)`, `random(low, high)`, `seed(n)`.

## Operators, lowest to highest precedence

`|>`, then `or`, then `and`, then `not`, then `== != < <= > >=` (no chaining), then `+ -`, then `* / %`, then unary `-`, then `@` and calls.

## Memory model

There's no garbage collector. Lists and new text live on the heap, and each one is recorded when it's made.

- **Outside any zone**, a list lives until the program ends, which is fine for most small programs.
- **Inside `zone [ ... ]`**, every list and new text made in the block is freed when the block ends, including on `give`, `quit` or `next`. In the zone example this keeps peak memory at about 11 MB instead of 80 MB.
- The compiler stops the two mistakes that would break this: storing a zone's list or new text into a name made outside the zone, and giving one back from inside a zone.
- Lists are passed to jobs by reference, so no copying.

## Safety checks (on by default)

- Reading or writing outside a list prints `crash on line N: index I is outside the list (its size S)` and exits with code 1.
- Integer division or `%` by zero prints `crash on line N: divided by zero`.
- `--fast` removes both checks. In the benchmarks the checks cost about 0-10%.

## Not in yet (planned)

Lists of text, reading single letters of a text, lists of lists, structs/records, modules/imports, closures, threads, and a self-hosted compiler (YupZ0 written in YupZ0).

## How the compiler works

1. **Lexer**: turns text into tokens. It handles `~~` notes and `{holes}` in text.
2. **Parser**: hand-written recursive descent that builds a syntax tree.
3. **Checker and code generator**: one pass that checks types and writes LLVM IR text.
4. **Runtime**: about 550 lines of hand-written LLVM IR for lists, text, zones, input, random numbers, printing and checks. From the C library it uses only basics: `printf`, `snprintf`, `malloc`, `realloc`, `free`, `exit`, `strlen`, `strcmp`, `strtoll`, `strtod`, `getchar`, `fflush` and `time`.
5. **LLVM -O3** through llvmlite turns the IR into machine code for your exact CPU.
6. **Link**: `zig cc` (installed by pip) joins the object file with the C runtime into an .exe. It's only a linker here, and no C source exists at any point.
