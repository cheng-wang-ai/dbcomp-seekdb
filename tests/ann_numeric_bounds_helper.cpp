// Focused production-helper interval tests; compile with TEST_COUNTERS and
// the exact arithmetic flags. Long double is an independent wider oracle on
// supported x86 builds. Database regressions separately verify Python truth.
#include <cfenv>
#include <cmath>
#include <cstdio>
#include <limits>
#include <random>
#include <vector>
#if defined(__x86_64__)
#include <xmmintrin.h>
#endif
extern "C" int mvdb_stage2_test_ann_bounds(const float*, const float*, size_t,
    double, double*, double*, double*);
int main(int argc, char **) {
    // Probe mode: repeated whitespace-delimited dim, radius, a[dim], b[dim].
    // Prints status and hexadecimal binary64 lower/upper/scalar lower bounds.
    if (argc > 1) {
        size_t dim; double radius;
        while (std::scanf("%zu %lf", &dim, &radius) == 2) {
            if (dim > 65536) return 11;
            std::vector<float> a(dim), b(dim);
            for (float &v : a) if (std::scanf("%f", &v) != 1) return 12;
            for (float &v : b) if (std::scanf("%f", &v) != 1) return 13;
            double lo=0, hi=0, scalar=0;
            int status=mvdb_stage2_test_ann_bounds(a.data(),b.data(),dim,
                                                   radius,&lo,&hi,&scalar);
            std::printf("%d %a %a %a\n",status,lo,hi,scalar);
            std::fflush(stdout);
        }
        return 0;
    }
    float zero = 0;
    double lo=0,hi=0,scalar=0;
    int state=mvdb_stage2_test_ann_bounds(&zero,&zero,1,0,&lo,&hi,&scalar);
    if (state==0) { std::puts("SKIP unsupported SIMD/FP state"); return 0; }
    if(state!=1 || lo!=0 || hi!=0 || scalar!=0) return 1;
    if(mvdb_stage2_test_ann_bounds(&zero,&zero,0,0,&lo,&hi,&scalar)!=-1 ||
       mvdb_stage2_test_ann_bounds(&zero,&zero,65537,0,&lo,&hi,&scalar)!=-1) return 2;
    std::mt19937 rng(9231);
    const size_t dims[]={1,3,4,5,15,16,17,19,20,31,32,33,63,64,65,127,128,4095,4096,65536};
    size_t checks=0;
    for(size_t dim:dims) for(int trial=0;trial<20;++trial) {
        std::vector<float>a(dim),b(dim),c(dim);
        for(size_t i=0;i<dim;++i) {
            int e=trial%5==0?-149:trial%5==1?120:trial%5==2?-60:0;
            a[i]=std::ldexp(float(int(rng()%201)-100)/128,e);
            b[i]=std::ldexp(float(int(rng()%201)-100)/128,e);
            c[i]=std::ldexp(float(int(rng()%201)-100)/128,e);
        }
        if(trial==19) { a[0]=std::numeric_limits<float>::max();
                       b[0]=-a[0]; c[0]=a[0]; }
        long double real_sq=0;
        for(size_t i=0;i<dim;++i) {
            long double d=(long double)a[i]-b[i]; real_sq+=d*d;
        }
        long double real=std::sqrt(real_sq);
        if(mvdb_stage2_test_ann_bounds(a.data(),b.data(),dim,0,&lo,&hi,&scalar)!=1 ||
           (long double)lo>real || (long double)hi<real) return 3;
        // c is a cluster center, b is an assigned row, a is the query.
        double radius_lo,radius_hi,discard;
        if(mvdb_stage2_test_ann_bounds(b.data(),c.data(),dim,0,
            &radius_lo,&radius_hi,&discard)!=1) return 4;
        if(mvdb_stage2_test_ann_bounds(a.data(),c.data(),dim,radius_hi,
            &lo,&hi,&scalar)!=1) return 5;
        double sum=0;
        for(size_t i=0;i<dim;++i) { double d=double(a[i])-double(b[i]);sum+=d*d; }
        if(scalar<0 || scalar>std::sqrt(sum)) return 6;
        ++checks;
    }
    const int original=std::fegetround();
    for(int mode:{FE_DOWNWARD,FE_UPWARD,FE_TOWARDZERO}) {
        if(std::fesetround(mode)!=0) return 7;
        if(mvdb_stage2_test_ann_bounds(&zero,&zero,1,0,&lo,&hi,&scalar)!=0) return 8;
    }
    std::fesetround(original);
#if defined(__x86_64__)
    const unsigned csr=_mm_getcsr();
    for(unsigned flag:{0x0040u,0x8000u}) {
        _mm_setcsr(csr|flag);
        int status=mvdb_stage2_test_ann_bounds(&zero,&zero,1,0,&lo,&hi,&scalar);
        _mm_setcsr(csr);
        if(status!=0) return 9;
    }
#endif
    float infinity=std::numeric_limits<float>::infinity();
    if(mvdb_stage2_test_ann_bounds(&infinity,&zero,1,0,&lo,&hi,&scalar)!=-1) return 10;
    std::printf("PASS %zu norm/triangle cases, invalid dimensions/nonfinite and abnormal FP-state fallbacks\n",checks);
}
