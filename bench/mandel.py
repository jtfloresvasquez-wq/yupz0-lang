import sys
size = int(sys.argv[1]); limit = 200; inside = 0
for py in range(size):
    ci = py * 2.0 / size - 1.0
    for px in range(size):
        cr = px * 3.0 / size - 2.0
        zr = zi = 0.0
        k = 0
        while k < limit and zr * zr + zi * zi <= 4.0:
            t = zr * zr - zi * zi + cr
            zi = 2.0 * zr * zi + ci
            zr = t
            k += 1
        if k == limit:
            inside += 1
print(f"points inside on a {size}x{size} grid: {inside}")
