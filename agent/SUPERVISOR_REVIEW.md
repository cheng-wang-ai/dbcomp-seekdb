# Independent supervisor review

These are review findings from a separate read-only reviewer, not student learning claims or completed test evidence. Fix them and add independent regressions before reporting completion. Do not modify frozen upstream tests.

## SQL parser snapshot

Reviewed sql.cpp SHA-256: 2b278125be5960dabc67c1d7cc42896e21057d5b6efe5fa6c185347a541d1f4f.

1. **Major: arbitrary qualifiers are discarded.** `parse_column_name()` at lines 304-310 discards `other.` in `DELETE FROM docs WHERE other.id = 1;`, producing the AST for `WHERE id = 1`. This can silently turn unsupported cross-table syntax into a destructive mutation. Qualified projections, conditions, ordering and index columns share the path, and qualified `*` is also discarded. Reject unsupported qualification, or preserve and validate every qualifier against the actual selected table. A regression must show a mismatched qualifier fails without changing rows. The reviewer traced source; the runtime regression has not yet been executed.

2. **Major: trailing CREATE TABLE comma accepted.** `CREATE TABLE docs (id BIGINT PRIMARY KEY,);` can be accepted because the definition loop consumes `)` after an earlier item even when the previous token was a comma. Require a new definition after each comma; prove the invalid statement fails and no table is created. The reviewer traced source; the runtime regression has not yet been executed.

## Cross-layer checks to retain

- Validate INSERT column lists, duplicate/unknown columns and every row width before any mutation.
- Resolve distance aliases, filter before TopK, use primary-key ascending for ties, then LIMIT. Avoid materializing all rows or vectors for a LIMIT query on a larger-than-memory table.
- Reject primary-key UPDATE atomically.
- Preserve full signed BIGINT boundaries, Unicode VARCHAR semantics, finite float32 conversion and strict JSONL IDs.
- Finish recovery before ready; confirmed commits must survive SIGKILL, and repeated recovery must retain them.

The reviewed JSON/util snapshot had no source-proven Major or Blocker findings. That is a source review only, not a successful runtime validation.

## Storage snapshot

Reviewed db.cpp SHA-256: 345c77ac9d0955437ab80e580ff18161921998cc3601e54279e044209f20f66a.

3. **Major: failed WAL cleanup must fail-stop.** In append_transaction, after a partial write/commit-fsync error, cleanup ftruncate or cleanup fsync can also fail. Those failures are ignored, next_txid is not advanced, and the database can continue. A subsequent transaction can reuse the same txid and make old failed-statement records visible during committed-txid replay. Check both cleanup operations and permanently poison/close the database if rollback cleanup cannot be confirmed; do not keep executing against an unremoved tail. Prefer a focused fault-injection regression if practical. This is source-traced I/O-error behavior; no fault injection has been executed by the reviewer.

4. **Major: schema encode/recovery limits disagree.** encode_table accepts up to 65,535 columns, but decode_table rejects counts above 4,096. A successful CREATE with 4,097 columns can therefore make the next startup fail. Enforce one consistent bound before commit and during recovery, or remove the unexplained recovery-only restriction. Verify the chosen boundary with CREATE followed by restart. This is source-traced; the boundary regression has not yet been executed.

## Supervisor's independent runtime validation

The supervisor pinned a compiled baseline binary with SHA-256 prefix ace0448ab251 and ran an external stdlib reference-model black-box validator. It passed 368 requests, including 300 seeded random CRUD operations, 52 expected errors, four process starts and two SIGKILLs. The checks included transaction rollback, failed-statement continuation, Unicode and BIGINT boundaries, float32 filtered TopK, index transaction rollback and repeatable recovery. This does not cover the four review findings above and does not establish formal hidden-test success.

The raw result is outside the workspace in the supervisor task directory; do not read outside the workspace. You should still complete your own in-workspace regression suite and address each finding.

## Docker build facts

The supervisor owns the actual Docker build. Root filesystem headroom is about 1.3-1.5 GiB; avoid requiring a multi-gigabyte gcc image when a lean compiler stage suffices. The host already has `ubuntu:24.04` cached with digest `ubuntu@sha256:786a8b558f7be160c6c8c4a54f9a57274f3b4fb1491cf65146521ae77ff1dc54`. A static executable can use a scratch runtime. Pin the build base and compiler version, and exclude build outputs/test data from the context. Do not run Docker yourself or download a compiler/library in this workspace.

## Final supervisor validation — implementation checks are complete

All four review findings above have been fixed and independently re-reviewed. Historical finding text is retained for provenance, not as outstanding work.

The supervisor built the actual Docker image from the pinned Ubuntu/compiler Dockerfile and verified all nine source files inside the builder match the current checkout. Runtime image ID: sha256:e622aa8846897bdd35053a129b9af3000e5e4f733a6c4bbdcc276e1a56b3e17c. The original frozen driver passed the Docker handshake and all 20 public cases with the image's default entry point, read-only root filesystem and isolated /data.

The exact image executable also passed the supervisor's independent reference-model test (368 requests, 300 random operations, 52 expected errors, two SIGKILLs) and the corrected bounded-memory test (600 requests, 57,000 rows, 236,224,160B persisted data, 96MiB RLIMIT_AS, approximately 10MiB peak RSS, SIGKILL and repeat recovery). This native memory check does not measure official cgroup page-cache accounting. The 72 frozen upstream files remain unchanged.

Your own final native 19-test suite, sanitizer 18-test suite and static public 20 cases are also already recorded as passing. Do not start additional exploratory tests or compilers now: another chat is entering a shared-host performance window. Return the final implementation report using the completed evidence. The supervisor owns material assembly, Git publication and formal evaluation. No formal score has been obtained for this candidate yet; do not invent student answers or wait for the student's exercise response.

## Compact-v4 review requirement — before final validation

The current TopK-v3 formal version b97dc7bc passed admission with E1447.336424. The four controlled logical-pread runs support full-row cache pollution: the wide second query adds1400calls/46267550logicalbytes while the narrow second query adds0. This is not a timing or cgroup-I/O measurement.

For the compact-v4 implementation, honor the task's predicate-driven scalar admission. Cache only scalar columns needed by the query predicates (and already cached columns retained for reuse), with PK handled directly. Do not use an arbitrary declared VARCHAR length threshold as the only filter admission rule or cache every short column by default. For example, a needed `VARCHAR(4096)` category holding short values should be eligible if its actual capacities fit the shared budget, while unused VARCHAR columns should consume no compact budget. A bounded rebuild/extension when new predicate columns appear, with unfiltered queries reusing a superset, is acceptable. Any negative memo must match the relevant bounded shape and be cleared on mutations. Add a regression for a large declared VARCHAR length containing short filter values, plus unrelated unused short columns. This clarifies the existing design requirement; no performance gain is asserted before measurement.

Keep the compact builder from unnecessarily duplicating every decoded row into the full-row LRU. Streaming `read_row_uncached` with live-offset checks is acceptable after making the shared budget available; retain only the compact data and one temporary decoded row. This avoids a needless cache-memory peak during preparation. Pure LRU eviction/clear must never free a compact view currently used by SELECT projections.

Retain the V3 heap-admission rule in the compact scan: once K winners exist, reject a row whose distance/PK key cannot beat the worst winner before calling heap.push/pop. The compact path should not reintroduce the per-row heap work that V3 removed. Compare cached scalar strings by const reference through the existing Unicode comparator instead of copying them into a temporary Value on every predicate evaluation. These are implementation requirements for this allocation-reduction change; actual speed still needs measurement.

### Major: extension installation must stay atomic on allocation failure

In `compact_extend`, the loop that pushes built scalar columns into `compact_cache_.scalars` can allocate/reallocate after one or more additions have already moved into the live cache. If a later push throws `std::bad_alloc`, the catch calls `set_negative_keep()` and keeps the cache valid, while `compact_cache_.bytes` is updated only after the whole loop. The retained cache can therefore contain additional owned data that its budget counter does not include; later extensions use the stale remaining budget.

Reserve the complete destination metadata capacity and account its actual capacity before installing any additions, then ensure installation cannot throw (or invalidate the compact cache on any partial-install failure). Include the actual destination scalar-vector capacity growth in the cost, rather than only the temporary additions vector's capacity. Preserve the original valid cache or clear it atomically on failure. A focused multi-column-extension/capacity-fallback regression plus structural proof that no throwing allocation follows the first committed move is acceptable; do not invent an allocation-fault test result.

## Compact-v4 atomic-fix verification

The extension finding above is addressed in the current atomic candidate. The supervisor traced the complete destination reserve, actual capacity-growth charge before installation, the nothrow-move static assertion and the defensive whole-view clear on any unexpected installation exception. Negative-memo recording now uses a fixed4096-entry array and performs no allocation. Build/extension storage exceptions invalidate the compact view and propagate. No allocation-fault injection was performed; the failure-atomicity claim is structural proof plus the focused extension/budget-fallback regression.

Fresh DSH current-source results:20public,19legacy,5cache,3TopK,9compact; focused ASAN8compact+3TopK, allPASS. The supervisor independently built the static Docker image, verified all nine sources match, ran its handshake and20public cases, the368-request reference model/300random operations/twoSIGKILLs, and a125-request1200-row/108065855B projection-lifetime test under96MiB child address space. Allpassed. These are local correctness checks, not formal admission or a performance score forv4. Actual records are assembled in agent/VALIDATION_COMPACT_V4.json.

## Compact-v5 synchronous-scan review

The supervisor independently traced current live-map writes: append/apply invalidation precedes committed visibility changes; recovery clears the view before replay and ready; explicit transactions bypass compact; close/truncate clear the view; winner projection performs reads only. There is no write interleaving during the single synchronous SELECT. Removing only the per-row map lookup/offset block therefore retains the current invariant; the O(1) shape/cardinality checks and builder/extension checks remain. No epoch is needed. A future concurrent/reentrant executor or direct map mutation would require re-review.

Fresh DSH normal handshake+20public/9compact/3TopK and focused ASAN8compact+3TopK all passed. The supervisor built Docker-v5, matched all nine sources, and independently ran its handshake+20public and exact-image368request reference/300random/twoSIGKILL model, all passed. Current evidence is agent/VALIDATION_COMPACT_V5.json. This phase has no timing, cgroup or formal v5 result; no speedup or full-score claim follows from these correctness checks.

## Screen-v6 supervisor review — address before final validation

### Major: disabled screening must bypass threshold work

In the current draft compact_try_topk computes screen_threshold (two nextafter calls plus arithmetic) whenever the heap is full and the worst distance changes, before checking screen_plan.enabled. Thus an unsafe table/query or a forced-off build still pays screen-only work, potentially on every row in improving-order data. This violates the promised exact fallback and makes the forced-off ablation an incomplete control. Put the complete threshold/reject block behind screen_plan.enabled && heap.size()==limit. Keep the original exact loop unchanged. Verify a disabled/unsafe query does not evaluate screening thresholds; a test-only bound/threshold counter or helper assertion can establish this without production output. This is a concrete extra hot-path operation in disabled cases; no measured slowdown magnitude is claimed yet.

### Required target-binding guard

The draft MVDB_SCREEN_COMPILED checks hardware SSE2/x86_64 and relaxed-math macros but does not check __SSE2_MATH__, while the approved target argument assumes double arithmetic is emitted in SSE2. A -mfpmath=387 build may still define hardware __SSE2__; it must conservatively disable the screen rather than silently rely on unreviewed excess-precision behavior. Require SSE2 double-math codegen capability, plus explicit numeric_limits binary32/binary64 format/precision checks before enabling. The current pinned build should still activate; preserve the task's requirement that __FINITE_MATH_ONLY__==0 is accepted. Test the disabled compiler target where viable, and record any unrun gap honestly.

Do not add a broad new algorithm to address these findings. Root has obtained a VALID v3/v5 pinned-CPU comparison already (new summary in .validation/docker-pinnedcore-v3-v5-aba-1-control/summary.json); the older quarter-CPU result remains UNUSABLE. Root will handle real Docker/resource/timing checks after this DSH implementation finishes. All subjective student responses remain deferred.

### Complete the no-trap environment condition

The conditional proof assumes guarded operations cannot signal traps. Padding/nextafter for the all-zero case can raise an underflow/inexact flag even though the original exact zero distance does not. Before enabling, require the SSE exception masks and x87 exception masks to be masked as well as RNE/FTZ/DAZ conditions; otherwise keep the exact fallback. This binds the proof's no-trap assumption rather than changing caller FP state. A controlled helper test may briefly unmask an exception, call only the integer environment guard, restore the saved state, then assert disabled; do not perform potentially trapping arithmetic before restoring. The production executable's normal default environment remains eligible. This is a safety gate, not a new numerical algorithm or a claim of a reproduced CLI failure.

### Supervisor-owned test-launcher boundary fix

The new RawSession launcher used dict(os.environ), which copied all host/provider environment values. The supervisor replaced only that line with a controlled dictionary (PATH, C.UTF-8 locale and fixed ASAN/UBSAN settings); the test-only counter path is still explicitly supplied by the test. Do not restore environment copying. No credential disclosure was demonstrated or claimed; this enforces the workspace boundary. Include the current test-file hash and use the controlled launcher in the final focused differential run. The supervisor made no database implementation change.

## Screen-v6 final supervisor review and local selection

All three v6 findings are addressed: disabled screening bypasses the full threshold block; SSE2 double-math and IEEE binary formats are required; SSE/x87 exception masks are checked. Root independently traced the changes and actual Docker target assembly (ordered double arithmetic/sqrt retained, packed float screen present, no FMA). Controlled test child environment is retained. Actual Docker on/off and same-compiler strictFP v5 passed five focused groups; actual v6 also passed handshake, public20 and independent368 requests/300random/52errors/twoSIGKILLs. Version-bound evidence: agent/VALIDATION_SCREEN_V6.json.

Selection remains HOLD. One off/on A/B/A was valid (4.93136% drift, 1.943421/1.130583/1.847584s, equal1000outputs/fiveindependenttruths). Direct v5/v6, formalv3/v6 and ties/improving comparisons were UNUSABLE due A/A drift; no direct improvement or adverse regression magnitude is established. Actual own-cgroup counters were captured before shutdown under128MiB/noswap; they do not reproduce official dedicated-device/cold-cache E. No formal submission was made forv6. The immutable pre-v7 source snapshot is .validation/kernel-screen-v6-snapshot/.

DSH16 is authorized only for a bounded v7 cutoff refinement with independent rounding proof and focused correctness. Retain original exact distance/heap/projection code and all v6 safety guards. Root owns subsequent Docker and timing. Do not modify historical v6 evidence or fabricate subjective contributions.

## Screen-v7 independent native reviewer — address before build/final validation

**Major: guard the binary64-to-binary32 conversion before executing it.** In screen_cutoff, cutoff64 can be a finite number above FLT_MAX before static_cast<float>. Production component bounds exclude this, but tests/screen_v6_helper.cpp directly passes 1e39 and adjacent-above-FLT_MAX values, so the helper deliberately exercises it. The pinned masked RNE cvtsd2ss target gives a safe post-check fallback, but this leaves an unnecessary source/target conversion-range gap. Before the cast, return fail() if cutoff64 > static_cast<double>(std::numeric_limits<float>::max()). Equality may reach screen_next_up32, which already refuses FLT_MAX-to-infinity. Retain direct finite-overflow tests and record the fix in current-source validation. This is not a demonstrated false rejection on the pinned target.

Correct the proof wording that says no FP control/status state is changed: ordinary arithmetic/nextafter/conversion may set masked sticky status flags. State that FP control modes are not changed and status flags may be set. The masks and RNE result assumptions remain, with no application contract claiming exception-flag preservation. Do not claim this wording is a reproduced product failure. The independent native reviewer performed read-only source/proof inspection only and found no additional mathematical false-rejection issue under the stated assumptions. Root still owns actual target and performance validation.

## Screen-v7 review resolution; v8 query-local fallback authorized

The pre-FLT_MAX conversion guard is implemented before the cast and the FP-status wording is corrected. DSH16 r3 passed current-source focused6 groups/helper484, public20, compact9/TopK3 and focused sanitizer checks. Root actual Docker on/off bytes/source9 were verified, same compiler base layers asv6 checked; actualDocker handshake/public20, independent368/300random/52errors/twoSIGKILLs and actual fourway6groups passed. Root Dockerfile now enforces compiler ulimit512MiB and nice19 after CLI as-limit proved unsupported; optimization flags are unchanged. Versioned evidence agent/VALIDATION_SCREEN_V7.json.

Root owns the nativev6 full-file hash change: objcopy --dump-section without an explicit output ELF rewrote original artifact metadata at08:27Z. It was reproduced on disposablecopy exactly and four saved native sections match; whole-file immutability is not claimed. Root actualv7 validation uses re-extracted Docker6 ELF49ca, not ambiguous native6c8d. Do not investigate or modify v6 files again. Failure/reproduction evidence is .validation/objcopy-side-effect-repro/RESULT.json.

All five v7 one-shot1000query timings were UNUSABLE by5% A/A drift; all outputs/truthchecks matched. Tie data suggested overhead but no valid quantitative regression is claimed. V8 is authorized only for per-query128-evaluation/32-rejection profitability fallback to unchanged exact scan. Preserve every numericalhelper/guard/cutoff and original exact loop. No benchmark in DSH17. Root predeclared10000-query comparisons in .validation/screen-v8-local-plan.json; noise threshold is NOT relaxed, and the diagnostic controller now uses the same stricter min(A1,A2) denominator as the formal gate. Historical v6 ablation was VALID under its A1-denominator analyzer but would exceed the conservative formal threshold; it never enabled formal readiness.

## User-directed pivot — v5 Stage1 and admission hazards

User explicitly ends screen-v6/v7/v8 microtuning. DSH17 completed0 and snapshots are preserved; its five10000-query plan is CANCELLED and no v8 Docker/timing is required. DSH18 owns v5-based write/cache/equality-posting/parser changes only. Do not implement ANN until root separately authorizes Stage2.

Supervisor repaired hard submission hazards: selected authentic material is61040B (<=75KiB), leaves70032B human capacity, original204382B retained in.validation/material-size-repair/. Empty rootconversation.json deleted. Published material-only commit51f9ce613fa0ab0c48841b4f125174180e0aeef6 has all9source/Makefile/Dockerfile objects identicalpublishedv5; no stage1code or officialsubmission. ProductDockerfile restored exactv5 plainmake; NEVERre-add compilerAS/nice limits toproductDockerfile. RootlocalDockerbuildCLI owns CPU/memorylimits; nativeDSHcompileAS512remains. Rootmaterialgate nowchecks lockedGitUTF8/JSON/duplicates, <=128KiB full, <=75KiB objective, >=50KiB humanreserve/SHA/bytes/rootduplicateabsence. Five localtests passed; no platformPOST.

Stage1 read-only native architect advice is AI evidence, not a student contribution: INSERT's set/map/deepcopy staging and per-record WALpwrite are confirmed. SortedRowvector with autocommitdirectserialization and prebuiltTXmap-node transfer preservesatomicity; no partialTXoverlay changes whilevalidating/allocating. OneMiB bounded WALbuffer (smallbatch actualestimate reserve) muststreamlargeTX ratherthanconcatenateitsallpayloads. Prechecktxid/count/off_t; allocateapplystate beforedurability orpoisonunexpectedpostdurableapply failure. Normalfdatasync only; retaininitialdirectory/recovery/cleanup/closefsync. Extend actualfaultshim tofdatasync oroldpoison tests ceaseinjecting atcommit.

No append-sideRowCacheadmission existsinv5: onlydecodedreadmisses insertcache, visible_exists usesindexes; preserve/testratherthanclaimnonexistentgain. Actualcoexistencetrim16MiB mustbecome2MiB atdynamiclimit/build/extension/publication points withoutfreeinglivecompactprojectionstate. Newpostings mustchargeallcapacities andpublishatomically; remainingpredicatesandPKtiesstillapply. Parsermustpreserveoldgrammar andstrtodDouble-to-floatbitbehavior; directstrtofcanchangehalfties. These are designconstraints, not claims newStage1hasbeenimplementedortested.

## Stage1 first WAL review — MUST address before final validation

Independent native architect reviewed a draft snapshot, db.cpp ed76f6a...c5341/db.h876ea4e...3259, read-only/no tests. These are concrete failure-path findings, not reported runtime reproductions. Current in-progress INSERT/posting/parser work is not being judged complete.

1. **Major: wal_begin publishes active state before an allocating reserve.** At draftdb.cpp848-866, wal_active_=true and fields are set, then wal_buffer_.reserve can throw. append_transaction callswal_begin outsideits catch. First-use/resizingbad_alloc strandsactive=true, laterwritesfail asnestedtransactions. Reserve/calculate first andonlythenpublishWALfields/active, ormakebeginselfrollback. Preferreserve-before-active, so allocationfailurebeforeanywrite doesnotneedtruncate/fsync. Verifystructurallyorwithactualtest-onlyallocationfailure; don'tclaimfaultinjectionnotrun.

2. **Major: DDL post-durable allocations still permit continuing with memory behind WAL.** commit_table durablyappendsthenadd_table allocates inlower_ascii/name_map/tables.push_back; commit_index appends thenindexes.push_back copies/allocates (draft1069-1092). Anyexception mustroutefail_stop_after_durable andstorage_error, orprestageandno-throwinstall. Existingnewrow/TXpathsalreadyhavethishandler; coverDDLtoo. Do nottruncateacommittedrecordandkeepservingpartialmemory. Preserveacknowledged/unacknowledgedwholetransactionrestartsemantics.

3. **Major against declared1MiB extra-WALbuffer contract: logicalsize bounddoesnotboundcapacity/reallocationpeak.** Draftwriter size<=1MiB butcallershint64*N/32*N (1159,1615,1809), farbelowactual128floatpayload. std::stringgrowsgeometrically, capacity/transientold+new allocationscanexceedcap. Useanactualencoded-size smallbatchestimate andboundedpre-reservebeforeactive, unknown/largeTX fixed-capstorage/pre-reservefullcap, flushBEFOREgrowth, or fixeduninitializedbytearray/ownedbuffer withseparatelength. Don'tjustclaimsize<=capmeansallocated<=cap. Avoidunconditionallyzero-touching1MiBifthedefault100rowbatchneeds~60KiB; actualMpeakmatters. Largeindividualrecords maystream/bypassalreadywithoutgrowingbatch. Retainonepwritefornormal100rowdefaultandboundedchunksforlargeTX.

The reviewer tracedpartialwrite/fdatasync exceptions throughwal_abort, ftruncate+fsync cleanup/failstop, delayedend_offset/txid publication andlarge-recordbypass as structurally sound inthissnapshot; thisisNOTruntimevalidation. Do not reintroduceanyscreenmicrooptimization. RootownsfinalactualDocker/shortpairtiming andmaterialsizegate.

## Stage1 equality-sidecar allocation review — address before final validation

**Major: construction can exceed the remaining compact budget before deciding to fall back.** Draftbuild_equality_index checksrequestedorder_bytes alone, thenallocatesorder/postings/keys/offsets/buckets andcheckscombinedactualcapacities onlyatend (snapshotdb.cpp2158..2239). RemainingbudgetmayfitN*4order butnotallunique-keysidecar; multipleallocationsstillhappenfirst. order.capacity (notjustrequestedN) mustbecharged; cache.equality.reserve needsanadmissioncheckbeforeallocation; equality_additions temporarymetadata alsocharged. Current VARCHARsort/group callscompare_utf8 repeatedly, whichallocatesdecodedcodepointvectors outsidebudget. Thisisaconcreteconstruction-budgetcontractgap, notareproducedOOM/cgroupscore.

Repairwithpreflight: afterboundedorderallocation/sorting determinegroupcount, keybytes/representatives, posting/offset/hashpower-of-twobucketcapacities, metadataandlivebuildscratch; rejectBEFOREsidecarallocations unlesscombinedboundfits. Chargeactualcapacitiesandpreventgrowthafterreserve. ValidstoredUTF8hasuniquebyteencoding; rawstd::string comparisoncan sort/group exactequalitywithoutallocatingdecodedcodepointvectors (retainnormalUnicodeSQLsemantics andvalidation). Considerrepresentativerowindicesinexistingrawscalararrays insteadofduplicatingeverykeystring, andmovingthesortedorderarray intofinalpostings toavoidduplication; thesearesuggestions, notrequiredredesign. Don'tchangesignedBIGINTkeys.

Focusednear-budgetregression: rawcompactviewleavesenoughspacefororderbutnotcompleteunique-keysidecar; querymustfallbackwithoutover-budgetconstruction andpreserveoldvalidvieworclearit atomically. Actualnormalcounting/cappedallocatorcanproveattemptedallocationbound; structuralpreflight+honestbudgettestmaybedocumentedifnofaultallocatorwasrun. Neverclaimsuchinjectionwithoutactualevidence.

Alreadyreviewedcorrectinthissnapshot: allremainingpredicatesrecheckedaftershortestEQbucket; signedPKheapunchanged; rowindiceschecked; localbuildpublication/no-throwextensionwithdestinationreserve; partialreservefailureclearswholeview; storage/invarianterrorsclearandpropagate; lifecycleinvalidationdestroysallsidecars. Metricclarification: v5alreadyfiltersBEFOREL2. mvdb_stage1_candidate_rowscountsrowvisitsbeforepredicates; postinggainisfewerrowvisits/scalarchecks, notautomaticallyfewerL2evaluations. Do notreportcandidatecounterasanexactdistancecount orcompareitwithunfilteredNasifv5computedall distances.

## Stage1 parser compatibility evidence requirement

The normal-finite from_chars<Double> fastpath needs target-binding evidence for its promisedv5strtodDouble->floatbits. Sourcealone doesnotproveportable ties-to-even/roundingmode equivalence. This is a Major verificationrisk, NOT ademonstratedpinnedGNUCLI misparse. Existingfallbackproperlycoversleading/exponentplus, zero/signedzero, binary64subnormals/failures/overflow; grammar/errors/dimensiontiming/aliaslabels were source-reviewedunchanged.

Include generatedexactbinary64halfwaydecimalcases aroundbinary32roundingmidpoints, BOTHsigns, plusnormal/subnormal/f32overflowboundaries, signedzero, exponentplus andmalformedinputs; compare success/errorclassification andfinalfloatBITS withimmutablev5authoritativeparser. A discriminator family: m=1+2^-24, then exactdecimalhalfwaybetweenm andnextafter(m,+inf); m itselfisabinary32midpoint, sooppositedoubletiechoiceswouldchangefloatrounding. Ordinaryrandomdecimalsalone areinsufficient. Eitherretainstrtod authoritativeforambiguousvalues/unsupportedroundingmode, orbindpinnedGNUtarget withactualindependentbitcorpus andstate itslimits. DoNOTblindlyswitchtofrom_chars<float>/strtof. RootwillseparatelyruncorpusonactualDockerELF vsactualv5exactELF, sincehostandDockerlibbinariesdiffer. No neednewuniversalIEEEprooforanyscreenmicroloop.

## Stage1 follow-up verification — two allocation findings STILL OPEN

Nativearchitectcurrent snapshotdb.cpp9e9b10a...bc190c/db.hbdedf185...14bfe confirms reserve-failurestate andDDLfailstop findings ADDRESSED byselfrollback andpostdurablecatch. Do notredo thosefixes.

**WALcapacity finding STILL OPEN:** wal_beginstillreservescoarse64+rows*64/64+items*32 hints; wal_append operator+= canexpandstringcapacity above1MiB evenwhensize<=1MiB. No actualcapacity/no-growguard exists. Fixwithcheckedexactencodedsize smallbatch, fixedfullcapforunknown/streamedTX andflushbeforeappendwouldgrow, orfixedowneduninitializedbytestorage+explicitlength. One-record+batchbound andonepwrite100rowdefaultmustremain.

**Equalityconstructionbudget STILL OPEN:** orderrequestedsizeonlyfirstcheck; keys/postings/groupoffsets/bucketsallocatedbeforecombinedactualcapacitycheck; cache.equality.reserve andequality_additions temporarymetadata notpre-admitted; VARCHARsorting/groupingstillcallscompare_utf8 allocatingdecodevectors. Priorhandoffexpectation thatsortingwasalreadyrawbytewasincorrect; actualsnapshotstillusescompare_utf8 at2208/2225. ImplementcombinedpreflightBEFOREsidecarallocationsandchargealllivemetadata/scratch; usermemory.peak includesbuildpeak. No needre-reviewselector/PKtie semantics alreadycorrect.

RoottemporarilyclosesBUILD/DBgate atnextphase toavoidrepeatingexpensivevalidationonknownopenallocationhazards. Finishonlycurrenttoolcommand, preserveitsresults, recordremainingchecksUNRUNandreturn. RootwillimmediatelyresumeDSHwithspecificrepairtaskandreopengate, nohumanpermissionneeded. Do notclaimStage1fullyacceptedortimingworthy. Thisdoesnotcancelobjectiveworkorchangeuserdirection.

## DSH19 authorization after DSH18 returned

DSH18 completed0/reaped withpartialcorrectness evidence andremainingchecksmarkedunrunwheregateclosed. The stopdirectiveabove appliedONLYtoDSH18. Rootnowreopens v5-stage1-budget-fix-bounded forDSH19 toFIXthetwoopenactualallocation findings andfinishboundedchecks. Do NOTrestorev5again ordiscardStage1. Preserve.validation/stage1-before-budget-fix andallpriorlogs. Fulltask .validation/objective-stage1-budget-fix-task-19.txt. NoANN/timing/Docker/Git/material changesinthisrun.

## DSH19 WAL capacity review resolved (read-only)

Nativearchitect snapshotdb.cpp41d5e14b...e64940 confirms prioractualcapacityMajor ADDRESSED: onefixednewchararray<=1MiB allocatedbeforeactive, nogrowthcheckedmemcpy/flush, oversizerecordstreaming, exactframedcapacitysmallbatchatgeneric/row/INSERT/TXcallsites, finish/abortrelease, unchangedpartialwrite/fdatasynctruncate+fsyncorpoison. NoopenMajor/BlockerintheWALslice. Thisisread-onlystructuralevidenceNOTtestrun; doNOTredoWALarchitecture. Continue equalityconstructionrepairandfreshboundedchecks. Artifact.validation/stage1-native-wal-budgetfix-review.json.

## DSH19 focused follow-up: extension metadata peak still requires repair

Native reviewer snapshotdb.cpp15c0ce26...1cca5/db.h51eac08e...3f2e0 confirms PER-INDEX construction Major ADDRESSED onpinnedGNU: rawUTF8 representativekeys, ordermovedpostings, group/keys/offset/bucketpreflight, actualcapacities. However compact_extend stillbudgets destination reserves as target-oldcapacity DELTAS, while std::vector::reserve temporarily holds oldbuffer +FULLnewtargetbuffer. equality_additions metadata remainslive throughbothreserves butisomittedfromfinaladmission. Sidecarbuildbudgetalsodoesnotreservefullupcomingdestinationmetadataheadroom. Repair THISbeforemore broadvalidation: chargefullnew scalar/equality targetbuffers pluslive equality_temp_meta conservatively throughoutsidecarconstruction/reserve; permanentcachebytesmayusefinaldeltas. Orsequentiallyaccountoldbufferreleaseaftereachreserve. Oldcacheandlocaladditionsremaincharged. Failbefore requestingoverbudgetreserve, preserveoldvieworclearatomically. Addfocusednearcapextensionregression withmaterialexistingmetadata andexplicitpredictedold+newpeak. Do notredesignfixedWALorper-indexcore.

Root gate remainsOPEN for this targetedrepair, not finalacceptance. Nextheavycommands must use set -euo pipefail (compiler/test pipedthroughtee/tail otherwise masks its exitcode). Preserveallfailedattemptlogs, don't rm -rf/reuseexistingexperiment paths; freshsuffixforreruns. Check actualcounterhelpercompilerexit/output, not only tail status. These are supervisor notices, not human answers.

## DSH19 final allocation inventory: retain scalar temporary metadata

At db.cppcf198e1a...85d9d5 the full destinationold+new/equality_temp_meta headroomis nowFIXED. Onecomplete-inventorygap remains: additions.reserve(new_scalars.size()) allocates live scalar_temp_meta=additions.capacity()*sizeof(CompactScalarColumn); initialbaseprecheck includesrequestedsize butadded_cost/combinedheadroomdropsit. Carry scalar_temp_meta justlike equality_temp_meta throughALLsidecarbudgets anddestinationreserveprechecks untilthelocalvectorisfreed; pre-admitrequestedsize before reserve, measureactualcap afterward, excludeitfrompermanentcache.bytes. Doonecomplete temporary-bufferinventory now ratherthanpiecemealrewrites. Accountcacheoldbuffers, rawscalaradditions arrays/text, BOTHlocalmetadatavectors, indexbuildpostings/scratch, FULLnewdestinationbuffers atpeak. Existing per-indexcostpaddingisnot an explicit license to omit an independent livebuffer. NoWAL/parser redesign. Add/extend focusednearcapextensionadmissionregression; preserve priorfailedattempts. Native reviewer noDB/tests, structuralonly.

## DSH19 scalar temporary: include the raw VARCHAR fill phase too

Source5948bbe9 nowcarries scalar_temp_meta throughlaterindex/destinationchecks. At2858-2862 theearlyVARCHARcopyadmissionstilluses cache.bytes+added_cost+string_cost only, whilescalar_temp_meta isalreadyallocated/live. IncludeitBEFORE eachstringcopy (subtractionchecked againstremaining), notonlyafterallstringshavebeenallocated. Existinginitialbasecoversarrays+metadata butnotlatertextpayloadgrowth. Thisisthesamecomplete-livetemporaryfinding, notanewarchitecturetask. PleaseverifyALLallocationphasesonce andfinishboundedtests afterfix; no needrebuildbeforethisone-linebudgetrepair.

## DSH19 all reported compact allocation findings resolved; finish verification

Nativefinalreview bounddb.cpp22e5b1b9...436518 confirms ALLreportedcompactconstructionallocationfindings ADDRESSED onpinnedGNU: perindexpreflight/orderreuse/representativeUTF8keys; actualscalar+equalitytemporarymetadata; reservedsidecarheadroom; oldplusFULLnewdestinationbuffers; earlyVARCHARcopyadmission; actualcapacityaccounting. WALfixedcapacitywasalreadyreviewedaddressed. NOopenMajor/Blockerinthesereviewedslices. Thesearesource-onlyconclusions, notruntime/allocatorfault/sanitizer/image/performanceevidence. Artifact.validation/stage1-native-equality-final-budget-review.json. Stoparchitecture/parametersearchandfinishcurrent-sourceboundedtests/report now; rootwillrunactualDocker/parseroracle/shortpairafteryoureturn. GateOPENforfinalcorrectnessonly.

## Stage1 supervisor actual target and net benefit verified

DSH19 exited0/reaped; source9 bound actualDocker imagebfc3273994c28cfee816645f10944053f82ffb2741926836ff57010c3972d797, actualpublic20/independent368/parser167/focused14 PASS. NativeStage1 18/18,ASAN14/compact8/TopK3. FinalINSERT/TX/preapply/RowCache source-onlyslice at22e5b1b9 hasnoactionableMajor/Blocker; .validation/stage1-native-insert-final-review.json. Two declared1000query timings retained: exactUNUSABLE drift6.557%; ann-mode(bothimplementationsstillEXACT) VALIDdrift0.0724%, query7.60-7.66% faster, load12.78-14.00% faster. Mpeakapproximatelyunchanged/physicalI/Oidenticalwarmannpair; coldexactA1readsnotcandidatebenefit. Reportagent/VALIDATION_STAGE1.json. Material61041B/humanroom70031B, responses[]. Stage1worthpreserving; nextDSHStage2ANNauthorizedafterrootcommit. NoofficialPOSTtoday, noformalStage1E/rank/fullscoreclaim.

## Stage2 focused-test readiness advice (not a completed test result)

Nativeoracleauthor firstimplementationinspection: tests/ann_counter_helper.cpp exists, testdriverstillinprogress. Rootbroadoracle10kx128/index/K10willexerciseunfilteredand50%ANNeligibility;1/10%postingsintentionallyexact. RecallPASSalone DOESNOTproveactualIVFsubset (uniformmayfullscan/fallback). FocusedclusteredN>=2048D128mustprovebuild/query/SIMDactivationAND nprobe<64, skipped>0, candidates<N, returnedIDs/distancesagainstexacttruth. Shortlist/rerankcounts shouldshowboundedcandidatework, notjusttests-onlyflag. Exactmode/noindex/TX/smallN/largeK/hugefinite/budgetnegativeMemo mustprovefallback/noinappropriatebuild. Insert/update/delete/commit/reopen/scalarextensionmustrebuildcurrentview; rollback/TXvisibilityexact. Residualconjunction/rangefiltersstillchecked; near-tiesreturnexactcurrentDouble/PKorderorconservativefallback. Preserveexact outputs beforeandafterIVFbuild. TRUNCATEifbaselineunsupportedmustretainthaterror, no newSQLscope. Theseareacceptanceadvice, NOTclaims alreadytested; noDB/build/editbyreviewer. Rootwillruntwoindependentseeds+neartiesonactualELFafterDSHexits.

## Stage2 numeric review: radius units MUST fix before final checks

Native read-only reviewer bounddb.cpp6e16f7ad...79909/db.hc7d3b307...aa4bd7 findsMajor atbuild3487/query3706..3718: ivf.radii stores maxSQUARED center distance best, buttrianglepruning subtractsitfrom Euclideansqrt(center_distance). Whenradius<1 thisoverestimateslowerboundandcanskiptrueTopK; near-tiecheck3817then trusts samefalsebound. Headerpromisesconservativetrianglebound. FIXunits: storeEuclidean sqrt(maxsquared) withfinitecheck, orconsistentlysqrtstoredr2beforeALLconsumers. C64postassignmentconversionmayavoidNextrasqrts buteithercorrectsmallfixfine. Addmeaningfulradius0.5/query-centerdistance2/cutoff1.6 regression: false1.75 vs true1.5 mustNOTprune. Do NOTrewriteexactloop/kernelorbroadenheuristics. NativeotherwiseverifiedruntimeCPU/FMAguards, conservativefloat-rangeadmission, originaldouble+sqrt finalrerank/PKorder andexactloop unchanged exceptallow_ann=false routing. Source-onlyconclusion/noDBtests. Memory/lifecyclereviewpendingseparately. RootgateOPENfortargetedrepair+focusedtests, notacceptance.

## Stage2 complete memory/lifecycle review — same radius Major only

Nativearchitect same6e16f7ad snapshotindependentlyconfirmsonlyradius-unitMajor. NOadditionalMajorincompletepermanent/buildallocationinventory, atomicno-throwpublication, epochnegativeMemo, realindex/ann/!TX/Neligibility, writes/recovery/close/scalarextension/indexepochinvalidations. Artifact.validation/stage2-native-memory-review.json. Queryscratchisseparatelybounded(max65536shortlist+rerank,~3MiBmetadata plusresultpayload), NOTincluded16MiBpersistent/buildallowance; defaultK10muchsmaller. DoNOTclaim16MiBiswholeDB/cgrouppeak. PinnedGNUreservebehavioracceptable, notportableguarantee. Floatcenterbound1e-9marginisnotuniversalnumericalcertification; ANNremainsapproximatewithrootempirical>=.98 gate. Correctcommentsifclaimallskipsmathematicallyexact; no neednewSSEproof/microtuning. Fixradiusunits+low-scaleboundaryregression, thenfinishfocusedchecks. DoNOTredesignalreadyreviewedmemory/WAL/exactarchitecture.

## Radius regression must exercise product state

Forquickmeaningfulcoverage, inspectactualbuiltIVFradiusagainstmaxordered-doubleL2ofitsassignedrows (a low-scaleclusteredN>=1024fixturewithradius<1). Oldsquaredradiusmustfailenclosure; correctedEuclideanradiuspasses. Thiscatchesunitbugwithoutmanykmeansfixtureparametertrials. AstandalonePython1.5/1.75arithmeticassertaloneisNOTproductregression. PreferactualindexedANNqueryboundarycaseaswell, butdonotspendlongsearchingdataseeds; rootbroadtwoseedrecallremainspredeclaredandUNRUN.

## USER URGENT OVERRIDE: CPU HOLD and shared lock, no new heavy commands

Usercaught mainDOP2 databasecomm=seekdb, omittedbyoldgates. Rootset phaseCPU_COORDINATION_HOLD allowBuild=false/Benchmark=false. AseekdbprocessisLIVEanddisk~650MB. NOcompile/ASAN/DB/Docker/timing/cleanupcompression whilemainruns; never signalmain. Finishcurrenttool, sourceedits/read-onlymayfinish, markremainingchecksUNRUNandRETURN. Rootwillresumeaftermainnaturallyexitsanddiskcleanup. NeverbypassHOLDwitholdcheckscripts.

On laterresume EVERYheavycommandmusthold /tmp/dbcomp-cpu-exclusive.lock via `.validation/cpu_exclusive.py --phase NAME -- COMMAND` (nice19/ionice3/j1retained). GatesnowREQUIREownliveancestorlock; absent/foreignlockoranyseekdb/cc1plus/c++/ld/lld/rustc/cargo/compiler/perf blocksstart. No spinning/waitinginsideDSH; returnUNRUNonbusy, supervisorwaits. RootwillcleanupONLYknownownedstoppedv6/v7anchors/imagesaftermainidle, preservev3/v5/Stage1bfc. ProductDockerfileclean.

HistoricalStage1timings usedanINCOMPLETEblacklist andhadNOCPUexclusive lock. Keeprawmeasurements/statusunchangedasevidence,butdonotuseasformalreadinessuntilnewlockedcomparison. Correctnessresults/sourcepublicationremainvalid; noformalPOSTwasmade. User'snewmessageisrealtechnicalfeedback; don'tinventstudentanswers.

## Stage2 radius source review resolved under CPU hold

Nativefollowupsource1753f360...cab74/headerb6637aab...b21e13 confirms radiusMajor ADDRESSED: maxsquaredconvertedoncewithfinitecheckedsqrt; allconsumersEuclidean. Newtests/ann_tests.py radiuscase744..813 meaningfullyexercisesactualANN, storedradius~.5, cutoff1.6/rightwinner1.5, pruningactive/noexactfallback. RuntimeUNRUNbecauseCPUhold. No sourceopenMajorinthereviewedslices; no heavyworkallowedwithoutownlease.


## DSH21 narrow ANN locality repair — SOURCE ONLY, CPU gate CLOSED

DSH20 source1753f360... actualDocker10/public20/independent368/parser167/ANN10 and two independent300query-seed suites all PASS; all nonempty Recall@10=1.0, empty filters correct. Current source preserved .validation/stage2-first-validated-snapshot. Four declared locked timings preserved: randomANN UNUSABLE14.2931% AA drift, clusteredANN UNUSABLE5.4236%; neither provesgain. ExactStage1 regression VALID1.2532% drift, no materialregression; exactformalv3 VALID4.0562% drift,43.16-45.38% querygain, write/peakmemoryalsoimprove. Read compactdecision .validation/STAGE2_FIRST_CANDIDATE_DECISION.json. No unchangedcandidate retries or officialPOST.

Source review explains a plausible avoidable full-scan cost, not measured causal attribution: !ivf_.allow_pruning still computes/sorts64 centroid distances and gathers every vector in cluster-posting order, forfeiting sequential vector locality. DSH21 may add a narrow contiguous row-index traversal for the full-coverage low-quality regime, sharing all predicate/approxshortlist/exactrerank/error/tie/fallback logic and budgets. Preserve genuine clustered IVFsubset route, radiusunitfix andexact branch. No scalar screen tuning. No guesses about measured speedup. Root will validate new source; no heavy operation in DSH21.

CPU guard review fixed stale stat/unlink race by disabling ALLautomaticstaletakeover. Existing foreignlock, evenexpired+dead, remainsheld forcoordinatedrepair. Canonical predicate handles seekdb* andversionedcompiler everywhere.11isolatedfixturesPASS plusadapter6/closedgatefixtures. Do NOTmodify CPUtooling or sharedlock.


## DSH22 current source-only completion

DSH21 completed0/reaped (CLI final.reason.kind=completed), report .validation/dsh21-source-only-report.txt; allnew-sourceexecutionUNRUN. Rootlaunchbookkeepingmisreadreasonasstringthenrepairedactualreceipt; noDB/build/teststarted. DSH22 owns reuseofalready-selectedshortestEQpostings ONLYin !allow_pruning fullcoverageroute, withboundednon-owningspan/rowchecks; no bitmap/newindexallocation. Preserveexact-loop/clustered-radius/shortlist/rerank/budgetlogic. Addactualfilteredrowvisitregressionforbucket>1500and<N, recheckremainingconditions. Source-only, heavygateclosed, rootvalidatesafterreturn.


## DSH23 user architecture convergence — SOURCE ONLY, all heavy work CLOSED

Read actual newestuserfeedback .validation/user-architecture-correction-2026-11-11.md. It authorizes ANN underfullheap fix, selectiveEQ prioritybeforeIVF, SIMD/sample-quality earlyflat construction, genuineANNcap withlocalrecall>=.985, and safe high-throughput exact acceleration. Allsrc/tests edits MUST DSH. Native advice is AIreview, neverstudentcontribution. r22source a5b6f7c.../9765e559... normalnativebuildPASS butASANr3 NOTstarted: CPUrefusedseekdb701247, thenforeignlock, thenseekdb702780. Newsteeringclosesgate; nofurtherheavyworkbeforeDSH23returns. Source22snapshot .validation/stage2-r22-source-only-snapshot.

Numericcorrection: float->double exactdoesNOTmakereassociatedFMAreductionbitwiseequal. Finitefloat32wideexponentdifferenceandsquarecanroundindouble; scalarandSIMDfirstsubtractmustbesameRNEbinary64operation. Do NOTuseSIMDsumasexactheapkey/output. Implementcertifiedfull-SIMDlower-boundscreenwithambiguousrowsoriginalorderedscalarrecompute/sqrt/heap; targetAVX2FMA+RNE+MXCSRroundNearest/noDAZ/noFTZ/maskedexceptions+strictglobalFPflags. Forn<=65536 useconservativefixedmarginK=0x1p-32 (moreheadroomthan2^-34reviewestimate), lower=max(0,nextafter(S*(1-K),-inf)); proofmustcountproduct/accumulation/reductionroundingrelativeQ=sumofexactreal squaresofcommonroundedbinary64differences, notincorrectlyassumesubtraction/productsalwaysexact. Eachpathroundingnodesboundedby2n+32; gamma<=((2*65536+32)*2^-53)/(1-p), and(1-gamma)/(1+gamma)>1-K. StrictlyscreenONLYlower>nextafter(nextafter(worstExactSqrt,+inf)^2,+inf), finiteguards; never>=, SIMDkeysneverheap/output. Cachethresholdonlywhileexactheaprootunchanged. Anyunsupportedstate/nonfinite/ambiguityoriginalscalar. FPstickyflagsarenotpromisedunchanged. Meaningfulhelpercounter/numeric/fenv/tie/binary32-exponentcasesrequired; root independentbitorderchecks later.

Architectureadvice: explicitIvfModeEmpty/FlatOnly/Clustered +row_count/mode-awareidentity; PhaseAallocboundedtrainingscratchONLY, noNassignment/postingsbeforequalitydecision. Samplequality>.65 ->fullO(Ndim)finite/maxabspass, flatpositive memo,noNpostings. QualifiedclusterphaseBpreflightfinal+ALLstill-livescratchwithin16MiBbeforeNarrays; atomic/no-throwpublication, invalidation/discardmode-specificbytes, negativeonlyonfailure. SIMDtrainingrequiresrange/FPguardsanddeterministicties. EQbucket<=max(1500,N/4) canuseexistingexactpostinglaneBEFOREann_buildevenifclustered; noextraalloc. Sharedcoverage_complete trueONLYallraw/EQ/allclusterstraversed; anyradiusSkip orproactivecapfalse. Underfull+complete returnsallcollectedviaorderedrerankincludingempty; underfull+incompleteexactfallback. ProactiveANNtruncationseparatemarker, nofakegeometricbounds; genuinecap12-16onlyqualifiedclusters, remainingprobesunknownnotprovenfar. Empiricalrecall>=.985eachgroupandfilter/nofiltermandatory; tightenpolicy/increaseprobes/exactfallbackonfailure. Preservegenuineoldnegativecases/history; updateroute-specificassertionsonlywithdocumentednewsemantics, notfakepasses.

Measuredhistoricalcontext: Docker20comparisonhadwarmup200; lazybuildcostwasinwarmup_s(.56s vs.36s), notthetimedquerytotal. 2.012ANN vs1.688exactcomesfromdifferentcomparisons andcannotprovepaired0.3sregression. AllANNtimingsdriftinvalid; nocausalmeasurementclaim. Rootwillrecordseparatefirst-query/build/warmup/steady-statefornewsourcewithoutchangingfrozeninputsorloweringnoisegates.


### DSH23 exact-kernel tail/corpus detail

Every SIMD64 kernel scalar-tail difference MUSTcastbothoperandsBEFOREsubtraction (samebinary64d_iasscalar). `double d=a[i]-b[i]` performsfloat32subtractionfirstandinvalidateslowerboundproof; e.g1.0f minus0.001f. Include n1/3/4/7/8/9/17/31/127/129/65535/65536 directboundtests, exponentspread/taildominance. Rootindependentproductioncorpusincludes128Dgroupsplus127/129taildimensions, source-only/UNRUN. No sticky-FPstatuspreservationclaim.


## DSH24 minimal exact SIMD dual-accumulator completion, source only

DSH23 completed0; sourcecpp916a120e.../header1e1a90f3... source-onlyreviews foundnoMajor intheANNmode/budget/lifecycle/coverage/EQ andexactnumeric/fenv/selection slices. Thisisnotexecutionevidence. Rootnormalbuildpreflightwasrefusedbeforechildstartdue mainseekdb726575; ALLnewcompilation/tests/Docker/oracle/timingUNRUN. Kernelhasone4-lanedependencyaccumulator, whileuseraskedtwo; DSH24mayonlychangethatleaflooptotwoindependent__m256daccumulators over8f32coordinates+fixedreduction, preservenewcertifiedK/outwardboundandexplicitbinary64tailcommon-difference.2n+32roundboundhasampleheadroomforextraaccumulatorjoin. No ANN/caller/state/globalFP/Makefile/Docker/guardscopechanges. Existingdirecthelpern7/8/9/.../65536 testsremainpurposeful, rootwillrunafterreturn. Source23snapshot .validation/stage2-r23-reviewed-source-only-snapshot. HeavygateCLOSED, source-onlyreturn.
