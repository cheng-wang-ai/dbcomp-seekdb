// Tests the actual production byte-screen helpers plus independent ordered-double oracles.
#include "db.cpp"
#include <array>
#include <chrono>
#include <iomanip>
#include <iostream>
#include <random>
#include <sched.h>
#include <sys/mman.h>
namespace diagnostic {
constexpr size_t dim=128,k=10;
constexpr uint32_t maximum=128*254*254;
constexpr double margin=0x1p-32;
using Query=std::array<float,dim>;
using Code=std::array<int16_t,dim>;
struct Winner{double distance;int64_t pk;};
using Result=std::array<Winner,k>;
struct Less{bool operator()(const Winner&a,const Winner&b)const{return a.distance!=b.distance?a.distance<b.distance:a.pk<b.pk;}};
bool encode(const float*x,int exponent,Code&code,double&radius){
 return mvdb::exact_byte_encode_128(x,exponent,code.data(),radius);
}
struct Data{
 size_t rows;std::vector<float>horizontal;std::vector<int8_t>codes;std::vector<int32_t>corrections;
 int exponent=0;double radius=0;bool valid=false;
 explicit Data(size_t n):rows(n),horizontal(n*dim),codes(n*dim),corrections(n){}
 void prepare(){
  valid=false;radius=0;if(!mvdb::exact_simd_state_ok())return;
  double biggest=0;
  for(float x:horizontal){if(!std::isfinite(x))return;biggest=std::max(biggest,std::abs(static_cast<double>(x)));}
  exponent=0;
  if(biggest!=0){int e;std::frexp(biggest,&e);exponent=e-7;if(std::ldexp(biggest,-exponent)>127)++exponent;}
  for(size_t row=0;row<rows;++row){Code code;double error;if(!encode(horizontal.data()+row*dim,exponent,code,error))return;
   radius=std::max(radius,error);for(size_t d=0;d<dim;++d)codes[row*dim+d]=static_cast<int8_t>(code[d]);}
  for(size_t row=0;row<rows;++row)corrections[row]=mvdb::exact_byte_row_correction_128(codes.data()+row*dim);
  valid=true;
 }
};
uint32_t cutoff(double w,int e,double r,double q){return mvdb::exact_byte_cutoff_128(w,e,r,q);}
__attribute__((target("avx2"),noinline)) uint32_t one_distance(const int8_t*x,const int16_t*q){return mvdb::exact_byte_l2_128(x,q);}
size_t advance(const int8_t*x,size_t rows,const int16_t*q,const uint32_t*p,size_t pos,size_t count,uint32_t limit){
 unsigned a=0,b=0;
 return mvdb::compact_advance_byte_128(x,rows,q,p,pos,count,limit,mvdb::ExactPreparedKind::Stack,a,b);
}
struct Heap {
    Result values{};
    size_t size = 0;
    size_t revision = 0;
    bool cutoff_valid = false;
    float cutoff = 0;
    void add(double distance, size_t row) {
        Winner candidate{distance, static_cast<int64_t>(row) - 5000};
        if (size < k) {
            values[size++] = candidate;
            std::push_heap(values.begin(), values.begin() + size, Less{});
        } else if (Less{}(candidate, values[0])) {
            std::pop_heap(values.begin(), values.end(), Less{});
            values.back() = candidate;
            std::push_heap(values.begin(), values.end(), Less{});
        } else return;
        ++revision;
        double square = 0;
        cutoff_valid = size == k && mvdb::exact_screen_cutoff(values[0].distance, square) &&
            mvdb::exact_float_screen_cutoff(square, dim, cutoff);
    }
    Result finish() {
        std::sort(values.begin(), values.begin() + size, Less{});
        return values;
    }
};

Result oracle(const Data &data, const Query &q, const std::vector<uint32_t> &p,
              bool filtered) {
    std::vector<Winner> all;
    const size_t count = filtered ? p.size() : data.rows;
    for (size_t index = 0; index < count; ++index) {
        const size_t row = filtered ? p[index] : index;
        double total = 0.0;
        for (size_t d = 0; d < dim; ++d) {
            const double difference = static_cast<double>(data.horizontal[row * dim + d]) -
                                      static_cast<double>(q[d]);
            total += difference * difference;
        }
        all.push_back({std::sqrt(total), static_cast<int64_t>(row) - 5000});
    }
    std::sort(all.begin(), all.end(), Less{});
    Result result{};
    std::copy_n(all.begin(), std::min(k, count), result.begin());
    return result;
}

void equal(const Result &a, const Result &b) {
    for (size_t i = 0; i < k; ++i)
        if (a[i].pk != b[i].pk || std::memcmp(&a[i].distance, &b[i].distance, sizeof(double))) {
            std::cerr << "result mismatch at " << i << '\n'; std::abort();
        }
}


struct Stats{size_t exact=0,rejected=0,refined=0;bool encoded=false;};
__attribute__((noinline)) Result run(const Data&data,const Query&query,const std::vector<uint32_t>&postings,bool filtered,int variant,Stats*stats=nullptr){
 Heap heap;alignas(32)double prepared[dim];mvdb::exact_materialize_query_f64_avx2(query.data(),prepared,dim);
 Code qcode;double qr=0;bool quantized=data.valid&&encode(query.data(),data.exponent,qcode,qr);
 alignas(64) uint8_t uq[dim];int32_t qnorm=0;
 if(variant!=0&&quantized)qnorm=mvdb::exact_byte_prepare_dot_query_128(qcode.data(),uq);
 if(stats)stats->encoded=quantized;
 const size_t count=filtered?postings.size():data.rows;unsigned misses=0,screen_misses=0;size_t revision=0;uint32_t limit=maximum;
 for(size_t pos=0;pos<count;++pos){
  const size_t before=pos;
  if(quantized&&heap.size==k){
   if(revision!=heap.revision){limit=cutoff(heap.values[0].distance,data.exponent,data.radius,qr);revision=heap.revision;}
   if(variant==0||!mvdb::exact_byte_dot_available())pos=mvdb::compact_advance_byte_128(data.codes.data(),data.rows,qcode.data(),filtered?postings.data():nullptr,pos,count,limit,mvdb::ExactPreparedKind::Stack,misses,screen_misses);
   else pos=mvdb::compact_advance_byte_dot_128(data.codes.data(),data.rows,uq,data.corrections.data(),qnorm,filtered?postings.data():nullptr,pos,count,limit,mvdb::ExactPreparedKind::Stack,misses,screen_misses);
  }else if(!quantized&&heap.cutoff_valid){
   pos=mvdb::compact_advance_coarse_128(data.horizontal.data(),data.rows,query.data(),filtered?postings.data():nullptr,pos,count,heap.cutoff,mvdb::ExactPreparedKind::Stack,misses,screen_misses);
  }
  if(stats)stats->rejected+=pos-before;
  if(pos==count)break;
  const size_t row=filtered?postings[pos]:pos;
  // Existing certified float32 cutoff: integer false positives are not
  // immediately sent through the more expensive ordered-double rerank.
  if(quantized&&heap.cutoff_valid){
   const float coarse=mvdb::ann_l2_sq_float32_avx2(data.horizontal.data()+row*dim,query.data(),dim);
   if(coarse>heap.cutoff&&coarse<=FLT_MAX){if(stats)++stats->refined;continue;}
  }
  double sum=mvdb::exact_l2_sq_authoritative(data.horizontal.data()+row*dim,query.data(),prepared,dim,true);
  if(stats)++stats->exact;
  heap.add(std::sqrt(sum),row);
 }
 return heap.finish();
}
uint32_t scalar_integer(const int8_t*x,const Code&q){uint32_t sum=0;for(size_t d=0;d<dim;++d){int v=int(x[d])-q[d];sum+=v*v;}return sum;}
double exact_distance(const float*x,const Query&q){double sum=0;for(size_t d=0;d<dim;++d){double v=double(x[d])-double(q[d]);sum+=v*v;}return std::sqrt(sum);}
void require(bool v,const char*what){if(!v){std::cerr<<"FAIL "<<what<<'\n';std::abort();}}

void fullsort_checks() {
 std::mt19937 rng(61001);size_t comparisons=0,boundaries=0,rejected=0,encoded=0,refined_checks=0;
 for(size_t count:{0,1,9,10,15,16,17,31,32,33,127,128,129,257}){
  Data data(count);
  for(int pattern=0;pattern<7;++pattern){
   Query q{};for(float&v:q)v=(int(rng()%2001)-1000)/500.f;
   for(size_t row=0;row<count;++row)for(size_t d=0;d<dim;++d){
    float v=(int(rng()%2001)-1000)/500.f;
    if(pattern==1)v=q[d];if(pattern==2)v=d==0?float((count-row)/3):0;
    if(pattern==3)v=(row+d)%3==0?FLT_MAX:-FLT_MAX;
    if(pattern==4)v=(row+d)%2?FLT_MIN:-std::numeric_limits<float>::denorm_min();
    if(pattern==5)v=std::nextafter(q[d],(row+d)%2?INFINITY:-INFINITY);
    if(pattern==6)v=(row+d)%2?0.f:-0.f;
    data.horizontal[row*dim+d]=v;
   }
   data.prepare();require(data.valid,"finite data preparation");
   for(size_t stride:{1,2,10,100}){std::vector<uint32_t>p;for(size_t row=0;row<count;row+=stride)p.push_back(row);
    auto expected=oracle(data,q,p,stride!=1);for(int v=0;v<2;++v){equal(expected,run(data,q,p,stride!=1,v));++comparisons;}}
  }
 }
 std::cout<<"{\"type\":\"fullsort\",\"comparisons\":"<<comparisons<<"}"<<std::endl;
}
struct IntegerPrepared{
 std::array<uint8_t,dim> uq{};int32_t qnorm=0;std::vector<int32_t> correction;
 IntegerPrepared(const int8_t*x,size_t rows,const Code&q):correction(rows){
  for(size_t d=0;d<dim;++d){int32_t v=q[d];uq[d]=static_cast<uint8_t>(v+128);qnorm+=v*v;}
  for(size_t row=0;row<rows;++row){int32_t c=0;for(size_t d=0;d<dim;++d){int32_t v=x[row*dim+d];c+=v*v+256*v;}correction[row]=c;}
 }
};
__attribute__((target("avx512f,avx512bw,avx512vl,avx512vnni")))
void compare_four(const int8_t*x,const Code&q,const IntegerPrepared&g,const std::array<size_t,4>&rows){
 uint8_t uq[dim];int32_t norm=mvdb::exact_byte_prepare_dot_query_128(q.data(),uq);
 require(norm==g.qnorm&&std::memcmp(uq,g.uq.data(),dim)==0,"actual query encoding/norm");
 const __m256i q0=_mm256_loadu_si256(reinterpret_cast<const __m256i*>(uq));
 const __m256i q1=_mm256_loadu_si256(reinterpret_cast<const __m256i*>(uq+32));
 const __m256i q2=_mm256_loadu_si256(reinterpret_cast<const __m256i*>(uq+64));
 const __m256i q3=_mm256_loadu_si256(reinterpret_cast<const __m256i*>(uq+96));
 for(size_t row:rows){
  int32_t c=mvdb::exact_byte_row_correction_128(x+row*dim);require(c==g.correction[row],"actual row correction");
  int32_t dot=mvdb::exact_byte_dot_128_vnni(x+row*dim,q0,q1,q2,q3);
  require(static_cast<uint32_t>(c+norm-2*dot)==scalar_integer(x+row*dim,q),"actual VNNI exact distance");
 }
}
size_t scan_checks = 0;
void compare_advance(const int8_t *x,size_t rows,const Code &q,const IntegerPrepared&g,const uint32_t *p,
                     size_t begin,size_t count,uint32_t threshold){
    unsigned a=16,b=16,c=16,d=16;
#ifdef MVDB_STAGE1_TEST_COUNTERS
    ::mvdb_byte_screen_rejections=0;
    ::mvdb_stage1_candidate_rows=0;
    ::mvdb_stage1_full_scan_rows=0;
#endif
    size_t expected=mvdb::compact_advance_byte_128(x,rows,q.data(),p,begin,count,threshold,mvdb::ExactPreparedKind::Stack,a,b);
#ifdef MVDB_STAGE1_TEST_COUNTERS
    const auto rejected=::mvdb_byte_screen_rejections;
    const auto candidates=::mvdb_stage1_candidate_rows;
    const auto full=::mvdb_stage1_full_scan_rows;
    ::mvdb_byte_screen_rejections=0;
    ::mvdb_stage1_candidate_rows=0;
    ::mvdb_stage1_full_scan_rows=0;
#endif
    for(auto method:{mvdb::compact_advance_byte_dot_128}){
    c=16;d=16;
#ifdef MVDB_STAGE1_TEST_COUNTERS
    ::mvdb_byte_screen_rejections=0;::mvdb_stage1_candidate_rows=0;::mvdb_stage1_full_scan_rows=0;
#endif
    size_t actual=method(x,rows,g.uq.data(),g.correction.data(),g.qnorm,p,begin,count,threshold,mvdb::ExactPreparedKind::Stack,c,d);
    require(expected==actual&&a==c&&b==d,"first survivor and adaptive miss state");
#ifdef MVDB_STAGE1_TEST_COUNTERS
    require(rejected==::mvdb_byte_screen_rejections&&candidates==::mvdb_stage1_candidate_rows&&full==::mvdb_stage1_full_scan_rows,"only actual rejected prefix updates counters");
#endif
    ++scan_checks;
    }
}
void batch_checks(){
    if(!mvdb::exact_byte_dot_available()){std::cout<<"PASS dot disabled: actual full-sort fallback follows"<<std::endl;return;}
    std::mt19937 rng(64001);size_t sums=0;
    for(size_t trial=0;trial<128;++trial){
        std::vector<int8_t> x(17*dim);Code q;
        for(auto &v:x)v=int(rng()%255)-127;
        for(auto &v:q)v=int(rng()%255)-127;
        if(trial==0){std::fill(x.begin(),x.end(),-127);q.fill(127);}
        if(trial==1){std::fill(x.begin(),x.end(),0);q.fill(0);}
        IntegerPrepared g(x.data(),17,q);
        for(size_t i=0;i<32;++i){std::array<size_t,4> rows;for(auto&r:rows)r=rng()%17;compare_four(x.data(),q,g,rows);sums+=4;}
        std::vector<uint32_t> p(18);std::iota(p.begin(),p.end(),0);std::shuffle(p.begin(),p.begin()+17,rng);
        if(trial%4==0)p[rng()%17]=UINT32_MAX;
        uint32_t v=scalar_integer(x.data()+(rng()%17)*dim,q);
        for(uint32_t threshold:{0U,maximum,maximum+1,UINT32_MAX,v? v-1:0,v,v+1})
          for(size_t n=0;n<=18;++n)for(size_t begin=0;begin<=n;++begin){
            compare_advance(x.data(),17,q,g,nullptr,begin,n,threshold);
            compare_advance(x.data(),17,q,g,p.data(),begin,n,threshold);
          }
    }
    const size_t page=static_cast<size_t>(sysconf(_SC_PAGESIZE));
    void *m=mmap(nullptr,page*2,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    require(m!=MAP_FAILED&&mprotect(static_cast<char*>(m)+page,page,PROT_NONE)==0,"batch guard mapping");
    Code q;q.fill(127);
    for(size_t rows=1;rows<=9;++rows){
        auto*x=reinterpret_cast<int8_t*>(static_cast<char*>(m)+page-rows*dim);
        std::fill_n(x,rows*dim,int8_t(-127));
        IntegerPrepared g(x,rows,q);
        std::vector<uint32_t>p(rows);std::iota(p.begin(),p.end(),0);
        for(size_t start=0;start<=rows;++start)for(uint32_t limit:{maximum-1,maximum}){
            compare_advance(x,rows,q,g,nullptr,start,rows,limit);
            compare_advance(x,rows,q,g,p.data(),start,rows,limit);
        }
        if(rows>=4){compare_four(x,q,g,{rows-4,rows-3,rows-2,rows-1});sums+=4;}
    }
    // Each operand ends at a protected page: no speculative next-row/query/norm reads.
    void *qm=mmap(nullptr,page*2,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    void *nm=mmap(nullptr,page*2,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    require(qm!=MAP_FAILED&&nm!=MAP_FAILED,"query/norm guard mapping");
    require(mprotect(static_cast<char*>(qm)+page,page,PROT_NONE)==0&&mprotect(static_cast<char*>(nm)+page,page,PROT_NONE)==0,"query/norm guard protection");
    auto*x=reinterpret_cast<int8_t*>(static_cast<char*>(m)+page-dim);std::fill_n(x,dim,int8_t(-127));
    auto*uq=reinterpret_cast<uint8_t*>(static_cast<char*>(qm)+page-dim);std::fill_n(uq,dim,uint8_t(255));
    auto*c=reinterpret_cast<int32_t*>(static_cast<char*>(nm)+page-4);*c=128*((-127)*(-127)+256*(-127));
    for(auto method:{mvdb::compact_advance_byte_dot_128}){
     unsigned a=16,b=16;require(method(x,1,uq,c,128*127*127,nullptr,0,1,maximum-1,mvdb::ExactPreparedKind::Stack,a,b)==1,"protected last row rejected");
     require(method(x,1,uq,c,128*127*127,nullptr,0,1,maximum,mvdb::ExactPreparedKind::Stack,a,b)==0,"protected cutoff tie retained");
     require(method(nullptr,0,nullptr,nullptr,0,nullptr,0,1,0,mvdb::ExactPreparedKind::Stack,a,b)==0,"invalid row before query read");
     require(method(nullptr,0,nullptr,nullptr,0,nullptr,0,0,0,mvdb::ExactPreparedKind::Stack,a,b)==0,"empty before query read");
    }
    munmap(qm,page*2);munmap(nm,page*2);munmap(m,page*2);
    IntegerPrepared g(nullptr,0,q);
    uint32_t bad[4]={0,1,2,3};
    compare_advance(nullptr,0,q,g,nullptr,0,4,0);
    compare_advance(nullptr,0,q,g,bad,0,4,0);
    std::cout<<"{\"type\":\"batch_checks\",\"integer_sums\":"<<sums<<",\"advance_state_checks\":"<<scan_checks<<"}"<<std::endl;
}

}
int main(){
 if(!mvdb::exact_byte_state_ok())return 77;
#ifdef MVDB_STAGE2_TEST_FORCE_AVX2_ONLY
 diagnostic::require(!mvdb::exact_byte_dot_available(),"forced AVX2 disables dot");
#endif
 diagnostic::batch_checks();diagnostic::fullsort_checks();
}
