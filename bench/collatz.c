#include <stdio.h>
#include <stdlib.h>
int main(int argc, char **argv) {
    long long n = atoll(argv[1]), best = 0, best_start = 0;
    for (long long start = 1; start < n; start++) {
        long long x = start, steps = 0;
        while (x != 1) {
            if (x % 2 == 0) x = x / 2; else x = 3 * x + 1;
            steps++;
        }
        if (steps > best) { best = steps; best_start = start; }
    }
    printf("longest chain below %lld: starts at %lld, %lld steps\n", n, best_start, best);
    return 0;
}
