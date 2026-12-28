# YupZ0: a new compiled language

> Status: early-stage personal project (v0.3, on hold). I designed the language and directed the build with Claude Code. Expect rough edges.

YupZ0 is a small language with its own look (`pin`, `box`, `job`, `when`, `spin`, `each`, `say`, `[ ]` blocks and `@` positions). Its compiler turns `.yz` files straight into native programs through LLVM, with no C or C++ source in between.

In my tests it ran between 0.76x and 1.12x the speed of C (about even overall) and **25x to 106x faster than Python**. The full table is in `bench/results.md`.

```
job fib(n: int) -> int [
    when n < 2 [ give n ]
    give fib(n - 1) + fib(n - 2)
]
say "fib(30) = {fib(30)}"
```

## Files

| File | What it is |
|---|---|
| `yzc.py` | the compiler, one file |
| `yz.bat` | Windows shortcut, so you can type `yz file.yz --run` |
| `SPEC.md` | the full language rules |
| `RESEARCH.md` | how other languages trade speed, syntax and memory |
| `examples/` | 10 small programs to learn from, in order (09 is text, 10 is a guessing game) |
| `bench/` | the same 5 programs in YupZ0, C and Python, plus `run_bench.py` |

## Setup on your PC (Windows 10, Ryzen 5 5600X)

1. **Python 3.12, 3.13 or 3.14.** If `py --version` in PowerShell shows one of those, skip this. Otherwise run:
   ```
   winget install Python.Python.3.13
   ```
   Then close and reopen PowerShell.
2. **The two compiler parts** (llvmlite = LLVM, ziglang = the linker). Both are normal pip packages, and I checked that Windows versions exist for Python 3.12 to 3.14:
   ```
   py -m pip install llvmlite ziglang
   ```
3. **Unzip** `yupz0.zip`, for example to `C:\yupz0`, then:
   ```
   cd C:\yupz0
   yz examples\01_hello.yz --run
   ```
   This makes `examples\01_hello.exe` and runs it. The first build can take a minute while zig sets up its Windows runtime once. After that, builds take about a second.

## Everyday use

```
yz myprogram.yz                 make myprogram.exe
yz myprogram.yz --run           make it and run it
yz myprogram.yz --run 40        run it with a value; read it in the program with arg(1)
yz myprogram.yz --fast          no safety checks, a little faster (only for tested code)
yz myprogram.yz --portable      an .exe that runs on other PCs, not tuned to your 5600X
yz myprogram.yz --emit-ir       also save the LLVM code, to see what the compiler made
```

By default the program is tuned to the CPU that builds it (your Zen 3). Use `--portable` before you share an .exe.

To play the guessing game:

```
yz examples\10_guess.yz --run
```

## Run the benchmarks yourself

No extra installs are needed. On Windows the C versions are built with zig's built-in clang.

```
cd bench
py run_bench.py
```

## What's verified and what isn't

- **Verified on Linux** (cloud machine, 4 threads): all 10 examples, including typed input for the guessing game, all 5 benchmarks with matching answers in YupZ0, C and Python, error messages, bounds checks, and zones freeing memory (about 11 MB peak instead of 80 MB in `06_zones.yz`).
- **Partly verified for Windows:** the compiler built valid Windows `.exe` files (PE32+, x86-64) for all 10 examples and 5 benchmarks with the same tools you'll use. They link to the C runtime built into Windows 10. **I haven't confirmed they run on Windows**, because I had no Windows machine, and the Windows emulator on my machine crashes even on its own programs. If something fails, send me the exact error text.
- **Speed on your 5600X is unconfirmed.** Expect the same pattern (C-level speed), but the exact times will differ.
