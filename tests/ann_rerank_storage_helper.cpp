// Durable regression: exercise actual production rerank storage in this TU.
// Link json.cpp, sql.cpp and util.cpp, but do not separately link db.cpp.
#include <algorithm>
#include <cassert>
#include <cstdlib>
#include <cstdio>
#include <new>
#include <type_traits>
#include "../src/db.cpp"
using mvdb::ExactCandidate;
using mvdb::ExactRerankBuffer;
static size_t allocations = 0;
static bool fail_allocations = false;
void *operator new(size_t n) {
    if (fail_allocations) throw std::bad_alloc();
    ++allocations;
    if (void *p = std::malloc(n ? n : 1)) return p;
    throw std::bad_alloc();
}
void operator delete(void *p) noexcept { std::free(p); }
void operator delete(void *p, size_t) noexcept { std::free(p); }
auto less = [](const ExactCandidate &a, const ExactCandidate &b) {
    if (a.distance != b.distance) return a.distance < b.distance;
    return a.pk < b.pk;
};
int main() {
    static_assert(std::is_trivially_default_constructible<ExactCandidate>::value);
    static_assert(sizeof(ExactCandidate)==24);
    for (size_t capacity : {size_t(0),size_t(1),size_t(64),size_t(255),size_t(256),size_t(257),size_t(600)}) {
        for (size_t used : {size_t(0),capacity/2,capacity}) {
            std::vector<ExactCandidate> reference;
            reference.reserve(used);
            size_t before = allocations;
            ExactRerankBuffer actual(capacity,used);
            assert(allocations-before == (capacity>256 && used>0 ? 1u : 0u));
            before=allocations;
            for (size_t i=0;i<used;++i) {
                ExactCandidate item{double((i*31)%13),int64_t(used-i),uint32_t(i)};
                actual.push_back(item); reference.push_back(item);
                assert(actual[i].row==i && actual[i].pk==item.pk);
            }
            assert(allocations==before);
            assert(actual.size()==used && actual.end()==actual.begin()+used);
            for (size_t prefix : {size_t(0),std::min(used,size_t(11)),used}) {
                if (used==0) continue;
                std::partial_sort(actual.begin(),actual.begin()+prefix,actual.end(),less);
                std::partial_sort(reference.begin(),reference.begin()+prefix,reference.end(),less);
                for(size_t i=0;i<used;++i) {
                    assert(actual[i].distance==reference[i].distance);
                    assert(actual[i].pk==reference[i].pk);
                    assert(actual[i].row==reference[i].row);
                }
            }
        }
    }
    // Removing this allocation means small reranks can succeed under pressure.
    fail_allocations=true;
    for(size_t capacity : {size_t(0),size_t(64),size_t(256)}) {
        ExactRerankBuffer buffer(capacity,capacity);
        for(size_t i=0;i<capacity;++i) buffer.push_back({double(i),int64_t(i),uint32_t(i)});
    }
    bool caught=false;
    try { ExactRerankBuffer buffer(257,257); } catch(const std::bad_alloc &) { caught=true; }
    assert(caught);
    ExactRerankBuffer empty_large(600,0); // vector reserve(0) remains allocation-free.
    fail_allocations=false;
    std::printf("PASS: allocation counts, boundary active ranges, sorting and bad_alloc; buffer=%zu bytes\n",sizeof(ExactRerankBuffer));
}
