# Exact integer-code dot-product screen

This accelerates the conservative byte screen proved in
`agent/EXACT_BYTE_SCREEN_PROOF.md`. It changes neither encoding nor the rejection
threshold. Quantized distances remain screening values; SQL output and heap keys
still use the original ordered-double distance and primary-key tie rules.

## Identity and range

For signed codes `x_i,q_i` in `[-127,127]`, define:

```text
C_x = sum(x_i*x_i + 256*x_i)       // stored int32 per row
U_i = q_i + 128                   // uint8 in [1,255]
Q   = sum(q_i*q_i)                // query int32
D   = sum(U_i*x_i)                // exact integer dot product
C_x + Q - 2*D = sum((x_i-q_i)^2)
```

VNNI's `dpbusd` takes unsigned `U` as the first multiplicand and signed `x` as
the second. Each product lies in `[-32385,32385]`; each four-product lane sum
lies in `[-129540,129540]`. A complete 128-coordinate dot has absolute value
at most 4,145,280. Every intermediate SIMD sum contains at most 128 products.
`C_x` lies in `[-2097024,6226048]`; `Q` lies in `[0,2064512]`. A conservative
absolute bound for the scalar expression is 16,581,120, below `INT32_MAX`.
The final nonnegative squared distance is at most 8,258,048. SIMD regrouping
and scalar operations are exact: no signed overflow, saturation or rounding.

Use `dpbusd`, not saturating `dpbusds`. `maddubs` is not a replacement: its
signed16 pair saturation would be invalid for this input range. Rejection
remains strict `distance > cutoff`; equality always survives.

## Ownership, preparation and fallback

Only 256-bit VNNI is integrated. The optional correction vector is prepared
from valid byte codes and charged by actual capacity against the active
shared-budget view. Count multiplication and remaining-budget subtraction are
checked. The staged vector is installed by `noexcept` swap after all validation;
no throwing work follows publication. Existing `sizeof(CompactCache)` base
accounting includes the added metadata. Scratch allowance remains explicit.
No other view is evicted to enable this optional path.

Budget/allocation failure leaves the existing AVX2 byte codes usable and records
a per-view attempted flag. Cache clear/move/stash carries all correction state;
scalar extension retains it, while visibility mutations and recovery invalidate
the whole view. No correction is stored on disk. The query uses a bounded
128-byte unsigned-code array and one int32 norm after existing safe encoding.

Runtime requires AVX512F/BW/VL/VNNI, with a forced-AVX2 test override. The existing
safe-byte CPU/FP/compiler gate still governs the enclosing path. Unsupported
CPUs and preparation failures use the original AVX2 byte advancement. Both
paths preserve miss/rejection bookkeeping and subsequent float refinement.

The first candidate and derived row are checked before loading the query. Each
loop row is checked before reading its 128-byte code and 4-byte correction.
Invalid/empty entry permits null unused operands. The product uses an ordinary
target attribute; diagnostic `noipa` attributes are not part of production.

## Evidence and references

The R72 diagnostic establishes the identity and performance hypothesis, not a
product resource or score claim. R73 tests cover the actual helpers against
independent scalar/full-sort references, guarded operand spans, prefix counters,
forced-AVX2 fallback and actual Database cache lifecycle/budget/failure paths.
Execution results and complete T/B/M measurements are recorded separately.

- [LLVM VNNI intrinsic documentation](https://clang.llvm.org/doxygen/avx512vlvnniintrin_8h.html): operand signedness and operation semantics.
- [Faiss vector codecs](https://github.com/facebookresearch/faiss/wiki/Vector-codecs): quantized representation context.

The implementation is independent and adds no external dependency.
