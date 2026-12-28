#include <stdio.h>
#include <stdlib.h>
long long fib(long long n) { return n < 2 ? n : fib(n - 1) + fib(n - 2); }
int main(int argc, char **argv) {
    long long n = atoll(argv[1]);
    printf("fib(%lld) = %lld\n", n, fib(n));
    return 0;
}
