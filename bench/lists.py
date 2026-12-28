import sys
n = int(sys.argv[1])
xs = []
for i in range(n):
    xs.append(i * 7 % 1000)
total = 0
for x in xs:
    total += x
print(f"sum of {len(xs)} values: {total}")
