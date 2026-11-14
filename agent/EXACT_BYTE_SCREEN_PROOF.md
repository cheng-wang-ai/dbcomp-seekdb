# R61 diagnostic proof (128D only, finite binary32 input)

This is a derived bound for this independent prototype, not a Faiss guarantee.

Require binary32/binary64 IEC559, round-to-nearest, no DAZ/FTZ, masked SIMD
exceptions, strict separate operations, and available AVX2. Otherwise disable
preparation/encoding. Keep the original ordered-double distance and PK ranking.

Choose a power-of-two step s=2^e, -155<=e<=122, so every scaled coordinate
x/s lies in [-127,127]. Binary32-to-double conversion and this scaling are
exact: the smallest possible nonzero scaled value is 2^-271 and the largest
is127. Round scaled values to nearest integers c in [-127,127]. The subtraction
x/s-c is exact by Sterbenz when c!=0 (nearest integer implies same sign and a
ratio between1/2 and2); c=0 is exact too. Nonzero residual squares are normal
binary64 (minimum2^-542). Products and128-term nonnegative sums therefore have
relative error bounded by gamma_129, where u=2^-53, gamma_n=nu/(1-nu).

Let m=2^-32. gamma_140 < 1.56e-14 << m. Define each residual radius as
nextUp(sqrt(fl(sum_hat*(1+m)))); zero sum gives exactly0. Even after the
multiplication and sqrt rounding, this exceeds the real residual norm, since
(1-gamma_129)*(1+m)*(1-u)*(1-u)^2 > 1. Use the maximum row radius r_x and the
query radius r_q. This bounds all rows without per-row floating arithmetic.

For an original row/query real Euclidean distance L, authoritative ordered
binary64 computation subtracts each coordinate, squares, adds128 terms, then
sqrt. Binary32 finite differences/products are in the normal binary64 range
(minimum nonzero squared difference2^-298; maximum sum below2^265), so standard
relative bounds apply. Combining subtraction, squaring, summation and sqrt
uses fewer than140 rounding nodes; authoritative distance d >= L*(1-gamma_140).
Thus U=nextUp(fl(w*(1+m))) upper-bounds real L whenever authoritative d<=w.
For w=0, absence of underflow implies L=0. Nonfinite/negative w disables rejection.

Triangle inequality in grid units gives
  ||c_x-c_q|| <= L/s + r_x + r_q <= U/s + r_x + r_q.
Scale U by ldexp(-e); require finite normal nonzero result for nonzero U
(otherwise disable). Power-of-two scaling is exact in that range. Round each
positive addition upward by nextafter, then round the final square upward.
Take ceil of this squared bound as integer cutoff. Disable rejection if it
reaches the maximum possible integer distance,128*254^2=8258048.

The AVX2 int16 difference is within[-254,254]. madd pair sums <=129032, and
all int32 partial/final sums <=8258048, so integer distance is exact. Reject
only if this exact integer sum is STRICTLY greater than the outward cutoff.
The contrapositive above proves any rejected row has authoritative d>w.
Equal distances and PK tie winners are not rejected. All remaining rows use
the original ordered-double rerank. Query encoding failures use the baseline.

This proof is restricted to128D and these guards. It does not establish cache
lifecycle correctness or product integration. Tests must exercise actual
finite cutoffs, integer arithmetic, boundary distances and disabled states.

## R62 composition

C retains the R61 integer bound and the existing R54 certified float32
cutoff. Each independently rejects only authoritative distances strictly
above the heap root; composing them preserves that property. Float screening
requires the same established FP guard and finite sum. Exact output and PK
ties remain determined by the original ordered-double rerank.

## R63 integration boundaries

Only eligible exact128D queries with at least2048 selected candidates, no
residual predicates and K<=64 attempt a sidecar. These are work-size heuristics,
not semantic changes. The sidecar belongs to CompactCache: writes, recovery and
existing cache clears invalidate it; stashes/moves preserve its capacity charge.
Scalar-only extensions preserve vector identity and start accounting from
cache.bytes. Preparation preflights live cache plus staged bytes and1024 bytes
scratch allowance. Publication uses nonthrowing swap and scalar assignments;
allocation failure leaves the original view usable. Query encoding failure or
unsupported FP state retains the existing scanner. No storage format changes.

Production advancement checks every posting row against total_rows before
forming a code pointer. Integer rejections use existing certified-skip counter
and miss-reset bookkeeping. The original float/double screen and authoritative
rerank remain in force for survivors; heap updates refresh the integer cutoff.
Full lifecycle and budget evidence must accompany acceptance of the candidate.

R63 additionally requires SSE2 binary64 compiler arithmetic (not x87 excess
precision), strict finite/fast-math macros, and masked x87 exceptions before
any added arithmetic. Controlled guard tests restore FP state before asserts.
