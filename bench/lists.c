#include <stdio.h>
#include <stdlib.h>
int main(int argc, char **argv) {
    long long n = atoll(argv[1]), len = 0, cap = 4, total = 0;
    long long *xs = malloc(cap * sizeof *xs);
    for (long long i = 0; i < n; i++) {
        if (len == cap) { cap *= 2; xs = realloc(xs, cap * sizeof *xs); }
        xs[len++] = i * 7 % 1000;
    }
    for (long long i = 0; i < len; i++) total += xs[i];
    printf("sum of %lld values: %lld\n", len, total);
    return 0;
}
