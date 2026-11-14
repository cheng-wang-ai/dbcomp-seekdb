# Composition of existing exact-safe byte and float rejection

The new helper is entered only through byte_screen_enabled and byte_dot_enabled,
which retain strict compiler/FP state checks and runtime AVX2/FMA plus
AVX512F/BW/VL/VNNI support. Unsupported paths retain the original byte/float logic.
Integer distance identity, original byte cutoff,128D four-accumulator FMA float
sum and conservative float cutoff are unchanged. Reject only integer>cutoff or
finite float sum>float_cutoff. Ties and all ambiguous/nonfinite sums survive.
The authoritative ordered-double heap and output remain unchanged.

The helper checks candidate bounds and posting row before accessing codes,
correction or vectors. Float vectors are read only after an integer ambiguity
and with valid float cutoff and selector misses<16. Each consumed row invokes
the original reject bookkeeping: candidate/fullscan, SIMD/prepared/skip/recovery
counts and both miss resets. Only integer rejections increment the byte counter.
No new allocation, cached metadata, ownership, transaction or persistence state.

The value result {candidate,float_checked} sets true only for the current valid
row whose float sum was computed and could not reject it. Empty/end/invalid or
gated-off paths return false. The caller initializes false every iteration and
uses the returned flag only to skip the duplicate float calculation for that
same row. It still increments the selector miss, performs the unchanged double
lower-bound check, backoff logic and ordered distance/heap update. The helper
cannot change the heap; its cutoff is therefore valid until return. Existing
refresh_exact_cutoffs updates after heap changes occur before the next iteration.
No float value becomes an exact key and no flag survives an iteration.

NaN/inf float sums cannot certify rejection; a true flag merely avoids repeating
the same failed coarse screen before the original double fallback. Float-rejected
rows no longer pass the caller's filtered prefetch site; this may alter performance
but not row eligibility. Returned rows retain original caller prefetch behavior.

Derivation and ownership review precede R82 execution. R81 prefix and fullsort
checks support composition; R82 tests actual helper and full Database counters,
including near ties, delayed recovery, filters, mutations and sidecar failures.
Reference: Neumann, PVLDB4(9),2011, https://www.vldb.org/pvldb/vol4/p539-neumann.pdf
provides the general locality motivation, not a proof of this implementation or
its performance. No external implementation or dependency is imported.
