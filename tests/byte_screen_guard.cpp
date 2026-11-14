// Only inspect state while exceptions are unmasked; restore before checking.
#include "db.cpp"
#include <cstdio>
#include <cstdlib>
void require(bool value){if(!value)std::abort();}
int main(){
#ifdef MVDB_EXPECT_BYTE_DISABLED
 require(!mvdb::exact_byte_state_ok());
 std::puts("PASS byte screen disabled for unsupported compiler arithmetic");
#else
 if(!mvdb::ann_simd_available())return 77;
 fenv_t saved;require(std::fegetenv(&saved)==0);require(std::feclearexcept(FE_ALL_EXCEPT)==0);
 require(mvdb::exact_byte_state_ok());
 for(int mode:{FE_UPWARD,FE_DOWNWARD,FE_TOWARDZERO}){require(std::fesetround(mode)==0);bool allowed=mvdb::exact_byte_state_ok();require(std::fesetenv(&saved)==0);require(!allowed);}
 require(std::feclearexcept(FE_ALL_EXCEPT)==0);
 unsigned csr=_mm_getcsr();
 for(unsigned value:{csr|0x40U,csr|0x8000U,csr&~0x80U}){_mm_setcsr(value);bool allowed=mvdb::exact_byte_state_ok();_mm_setcsr(csr);require(!allowed);}
 unsigned short control;__asm__ volatile("fnstcw %0":"=m"(control));
 unsigned short unmasked=static_cast<unsigned short>(control&~1U);
 __asm__ volatile("fldcw %0"::"m"(unmasked));bool allowed=mvdb::exact_byte_state_ok();__asm__ volatile("fldcw %0"::"m"(control));require(!allowed);
 require(std::fesetenv(&saved)==0);std::puts("PASS byte screen rounding, DAZ, FTZ, SSE/x87 exception guards");
#endif
}
