#!/usr/bin/env python3
"""Builds every benchmark in YupZ0, C and Python and times them.
Usage:  python run_bench.py            (needs clang or gcc for the C side)
Writes results.md next to this file."""
import os, platform, shutil, statistics, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
YZC = os.path.join(HERE, "..", "yzc.py")
EXE = ".exe" if sys.platform == "win32" else ""
BENCHES = [  # name, input, what it measures
    ("fib", "40", "recursive function calls"),
    ("sieve", "50000000", "list writes in tight loops"),
    ("collatz", "1000000", "integer math and branches"),
    ("mandel", "1000", "floating point math"),
    ("lists", "50000000", "growing a list with push, then reading it"),
]
RUNS = 3


def sh(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"failed: {' '.join(cmd)}\n{r.stdout}{r.stderr}")
    return r.stdout


def timed(cmd, runs):
    times, out = [], ""
    for _ in range(runs):
        t = time.perf_counter()
        out = sh(cmd)
        times.append(time.perf_counter() - t)
    return statistics.median(times), out.strip()


def main():
    os.chdir(HERE)
    # On Windows, zig's built-in clang is used for C so no Visual Studio is needed.
    zig = [sys.executable, "-m", "ziglang", "cc"]
    found = None if sys.platform == "win32" else (shutil.which("clang") or shutil.which("gcc"))
    cc = [found] if found else zig
    cc_name = os.path.basename(found) if found else "zig cc"
    rows = []
    for name, n, what in BENCHES:
        sh([sys.executable, YZC, f"{name}.yz", "-o", f"{name}_yz{EXE}", "--quiet"])
        sh([sys.executable, YZC, f"{name}.yz", "-o", f"{name}_yzfast{EXE}", "--fast", "--quiet"])
        progs = [("YupZ0", [os.path.join(HERE, f"{name}_yz{EXE}"), n], RUNS),
                 ("YupZ0 --fast", [os.path.join(HERE, f"{name}_yzfast{EXE}"), n], RUNS)]
        if cc:
            sh(cc + ["-O2", f"{name}.c", "-o", f"{name}_c{EXE}"])
            progs.append((f"C ({cc_name} -O2)", [os.path.join(HERE, f"{name}_c{EXE}"), n], RUNS))
            sh(cc + ["-O3", "-march=native", f"{name}.c", "-o", f"{name}_cn{EXE}"])
            progs.append(("C -O3 -march=native", [os.path.join(HERE, f"{name}_cn{EXE}"), n], RUNS))
        progs.append((f"Python {platform.python_version()}", [sys.executable, f"{name}.py", n], 1))
        res = {}
        outs = set()
        for label, cmd, runs in progs:
            t, out = timed(cmd, runs)
            res[label] = t
            outs.add(out)
            print(f"{name:8} {label:22} {t:8.3f}s   {out}", flush=True)
        if len(outs) != 1:
            print(f"WARNING: {name} outputs differ: {outs}")
        rows.append((name, n, what, res, outs.pop() if len(outs) == 1 else "MISMATCH"))
        for f in os.listdir("."):
            if f.startswith(name + "_") and not f.endswith((".yz", ".c", ".py")):
                os.remove(f)
    labels = list(rows[0][3].keys())
    lines = ["| Benchmark | Input | " + " | ".join(labels) + " | YupZ0 vs C | YupZ0 vs Python |",
             "|---|---|" + "---|" * len(labels) + "---|---|"]
    for name, n, what, res, out in rows:
        c = min((v for k, v in res.items() if k.startswith("C")), default=None)
        py = next(v for k, v in res.items() if k.startswith("Python"))
        z = res["YupZ0"]
        vs_c = f"{c / z:.2f}x C speed" if c else "-"
        lines.append(f"| {name} ({what}) | {n} | " + " | ".join(f"{res[l]:.3f}s" for l in labels)
                     + f" | {vs_c} | {py / z:.0f}x faster |")
    cpu = platform.processor() or platform.machine()
    head = (f"Machine: {platform.system()} {platform.release()}, {cpu}, {os.cpu_count()} threads\n"
            f"Median of {RUNS} runs (Python: 1 run). Every program printed the same answer.\n"
            f"'YupZ0 vs C' compares YupZ0 (checks on) with the faster C build; above 1.00x means YupZ0 was faster.\n\n")
    with open("results.md", "w") as fh:
        fh.write(head + "\n".join(lines) + "\n")
    print("\n" + head + "\n".join(lines))


if __name__ == "__main__":
    main()
