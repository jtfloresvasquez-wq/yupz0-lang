#include <stdio.h>
#include <stdlib.h>
int main(int argc, char **argv) {
    long long size = atoll(argv[1]), limit = 200, inside = 0;
    for (long long py = 0; py < size; py++) {
        double ci = (double)py * 2.0 / (double)size - 1.0;
        for (long long px = 0; px < size; px++) {
            double cr = (double)px * 3.0 / (double)size - 2.0;
            double zr = 0.0, zi = 0.0;
            long long k = 0;
            while (k < limit && zr * zr + zi * zi <= 4.0) {
                double t = zr * zr - zi * zi + cr;
                zi = 2.0 * zr * zi + ci;
                zr = t;
                k++;
            }
            if (k == limit) inside++;
        }
    }
    printf("points inside on a %lldx%lld grid: %lld\n", size, size, inside);
    return 0;
}
