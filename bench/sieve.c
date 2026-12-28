#include <stdio.h>
#include <stdlib.h>
int main(int argc, char **argv) {
    long long n = atoll(argv[1]), count = 0;
    char *composite = calloc(n, 1);
    for (long long i = 2; i < n; i++)
        if (!composite[i]) {
            count++;
            for (long long j = i * i; j < n; j += i) composite[j] = 1;
        }
    printf("primes below %lld: %lld\n", n, count);
    return 0;
}
