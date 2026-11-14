// Test-only direct inclusion binds this transcript to the selected source tree.
#include "db.cpp"
#include <sys/mman.h>
#include <unistd.h>
#include <random>
#include <cstdio>
#include <cstdlib>

static void emit(const float *a, const float *b, size_t n) {
    const float value = mvdb::ann_l2_sq_float32_avx2(a, b, n);
    uint32_t bits;
    std::memcpy(&bits, &value, sizeof(bits));
    std::printf("%zu %08x\n", n, bits);
}

int main() {
    if (!mvdb::exact_simd_state_ok()) return 77;
    std::mt19937 rng(981431);
    size_t checks = 0;
    const size_t dims[] = {0,1,7,8,9,31,32,33,64,127,128,129,255,256,257,511,512,1024,4095,4096,65536};
    for (size_t n : dims) {
        std::vector<float> a(n), b(n);
        for (int trial = 0; trial < 320; ++trial) {
            for (size_t i = 0; i < n; ++i) {
                uint32_t x = rng(), y = rng();
                // Include all finite exponents, subnormals, zeros and near ties.
                if ((x & 0x7f800000U) == 0x7f800000U) x &= ~0x00800000U;
                if ((y & 0x7f800000U) == 0x7f800000U) y &= ~0x00800000U;
                std::memcpy(&a[i], &x, 4); std::memcpy(&b[i], &y, 4);
                switch (trial % 8) {
                    case 0: a[i] = float(int(x % 20001) - 10000) / 8192; b[i] = float(int(y % 20001) - 10000) / 8192; break;
                    case 1: b[i] = a[i]; break;
                    case 2: a[i] = (x & 1) ? 0.0f : -0.0f; b[i] = (y & 1) ? 0.0f : -0.0f; break;
                    case 3: x &= 0x807fffffU; y &= 0x807fffffU; std::memcpy(&a[i], &x, 4); std::memcpy(&b[i], &y, 4); break;
                    case 4: b[i] = std::nextafter(a[i], 0.0f); break;
                    default: break;
                }
            }
            emit(a.data(), b.data(), n); ++checks;
        }
    }
    const size_t page = static_cast<size_t>(sysconf(_SC_PAGESIZE));
    void *m1 = mmap(nullptr, page * 2, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    void *m2 = mmap(nullptr, page * 2, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (m1 == MAP_FAILED || m2 == MAP_FAILED) return 2;
    if (mprotect(static_cast<char *>(m1)+page, page, PROT_NONE) || mprotect(static_cast<char *>(m2)+page, page, PROT_NONE)) return 3;
    for (size_t n = 1; n <= page/sizeof(float); ++n) {
        float *a = reinterpret_cast<float *>(static_cast<char *>(m1)+page)-n;
        float *b = reinterpret_cast<float *>(static_cast<char *>(m2)+page)-n;
        for (size_t i=0; i<n; ++i) { a[i]=float(i)/17; b[i]=-float(i)/31; }
        emit(a,b,n); ++checks;
    }
    munmap(m1,page*2); munmap(m2,page*2);
    const unsigned csr = _mm_getcsr();
    for (unsigned mask : {0x0040U,0x8000U,0x6000U}) {
        _mm_setcsr(csr | mask);
        const bool enabled=mvdb::exact_simd_state_ok();
        _mm_setcsr(csr);
        if (enabled) return 4;
    }
    std::printf("PASS %zu bit transcript cases; guard pages and disabled FP states\n",checks);
}
