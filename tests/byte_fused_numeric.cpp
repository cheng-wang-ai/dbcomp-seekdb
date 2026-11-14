// Actual production fused helper; adapters only expose its counter deltas.
// Tests the actual production byte-screen helpers plus independent ordered-double oracles.
#include "db.cpp"
#include <array>
#include <climits>
#include <chrono>
#include <iomanip>
#include <iostream>
#include <random>
#include <sched.h>
#include <sys/mman.h>
namespace mvdb {
using FusedChecked = ExactByteFloatAdvanceResult;
template<bool Track>
FusedChecked diagnostic_fused_checked(const int8_t*codes,size_t rows,const uint8_t*q,const int32_t*c,int norm,const uint32_t*p,size_t pos,size_t count,uint32_t cutoff,ExactPreparedKind kind,unsigned&m,unsigned&s,const float*v,const float*fq,bool valid,float ft,size_t*rejected){
 const auto before=::mvdb_fused_float_rejections;
 auto result=compact_advance_byte_float_128(codes,rows,q,c,norm,p,pos,count,cutoff,kind,m,s,v,fq,valid,ft);
 if constexpr(Track)*rejected+=::mvdb_fused_float_rejections-before;
 return result;
}
template<bool Track>
size_t diagnostic_fused_advance(const int8_t*codes,size_t rows,const uint8_t*q,const int32_t*c,int norm,const uint32_t*p,size_t pos,size_t count,uint32_t cutoff,ExactPreparedKind kind,unsigned&m,unsigned&s,const float*v,const float*fq,bool valid,float ft,size_t*rejected){return diagnostic_fused_checked<Track>(codes,rows,q,c,norm,p,pos,count,cutoff,kind,m,s,v,fq,valid,ft,rejected).candidate;}
}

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
  for(size_t row=0;row<rows;++row){int32_t c=0;for(size_t d=0;d<dim;++d){int32_t x=codes[row*dim+d];c+=x*x+256*x;}corrections[row]=c;}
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


struct Stats{size_t exact=0,rejected=0,refined=0,prechecked=0;bool encoded=false;};
__attribute__((noinline)) Result run(const Data&data,const Query&query,const std::vector<uint32_t>&postings,bool filtered,int variant,Stats*stats=nullptr){
 Heap heap;alignas(32)double prepared[dim];mvdb::exact_materialize_query_f64_avx2(query.data(),prepared,dim);
 Code qcode;double qr=0;bool quantized=data.valid&&encode(query.data(),data.exponent,qcode,qr);
 alignas(64) uint8_t uq[dim];int32_t qnorm=0;
 if(quantized)for(size_t d=0;d<dim;++d){const int32_t v=qcode[d];uq[d]=static_cast<uint8_t>(v+128);qnorm+=v*v;}
 if(stats)stats->encoded=quantized;
 const size_t count=filtered?postings.size():data.rows;unsigned misses=0,screen_misses=0;size_t revision=0;uint32_t limit=maximum;
 for(size_t pos=0;pos<count;++pos){
  const size_t before=pos;size_t internal_float=0;bool float_checked=false;
  if(quantized&&heap.size==k){
   if(revision!=heap.revision){limit=cutoff(heap.values[0].distance,data.exponent,data.radius,qr);revision=heap.revision;}
   if(variant==2&&mvdb::exact_byte_dot_available()){
    mvdb::FusedChecked result;
    if(stats)result=mvdb::diagnostic_fused_checked<true>(data.codes.data(),data.rows,uq,data.corrections.data(),qnorm,filtered?postings.data():nullptr,pos,count,limit,mvdb::ExactPreparedKind::Stack,misses,screen_misses,data.horizontal.data(),query.data(),heap.cutoff_valid,heap.cutoff,&internal_float);
    else result=mvdb::diagnostic_fused_checked<false>(data.codes.data(),data.rows,uq,data.corrections.data(),qnorm,filtered?postings.data():nullptr,pos,count,limit,mvdb::ExactPreparedKind::Stack,misses,screen_misses,data.horizontal.data(),query.data(),heap.cutoff_valid,heap.cutoff,nullptr);
    pos=result.candidate;float_checked=result.float_checked;if(stats&&float_checked)++stats->prechecked;
   }else if(variant==1&&mvdb::exact_byte_dot_available()){
    if(stats)pos=mvdb::diagnostic_fused_advance<true>(data.codes.data(),data.rows,uq,data.corrections.data(),qnorm,filtered?postings.data():nullptr,pos,count,limit,mvdb::ExactPreparedKind::Stack,misses,screen_misses,data.horizontal.data(),query.data(),heap.cutoff_valid,heap.cutoff,&internal_float);
    else pos=mvdb::diagnostic_fused_advance<false>(data.codes.data(),data.rows,uq,data.corrections.data(),qnorm,filtered?postings.data():nullptr,pos,count,limit,mvdb::ExactPreparedKind::Stack,misses,screen_misses,data.horizontal.data(),query.data(),heap.cutoff_valid,heap.cutoff,nullptr);
   }else if(mvdb::exact_byte_dot_available())pos=mvdb::compact_advance_byte_dot_128(data.codes.data(),data.rows,uq,data.corrections.data(),qnorm,filtered?postings.data():nullptr,pos,count,limit,mvdb::ExactPreparedKind::Stack,misses,screen_misses);
   else pos=mvdb::compact_advance_byte_128(data.codes.data(),data.rows,qcode.data(),filtered?postings.data():nullptr,pos,count,limit,mvdb::ExactPreparedKind::Stack,misses,screen_misses);
  }else if(!quantized&&heap.cutoff_valid){
   pos=mvdb::compact_advance_coarse_128(data.horizontal.data(),data.rows,query.data(),filtered?postings.data():nullptr,pos,count,heap.cutoff,mvdb::ExactPreparedKind::Stack,misses,screen_misses);
  }
  if(stats){stats->rejected+=pos-before-internal_float;stats->refined+=internal_float;}
  if(pos==count)break;
  const size_t row=filtered?postings[pos]:pos;
  // Existing certified float32 cutoff: integer false positives are not
  // immediately sent through the more expensive ordered-double rerank.
  if(quantized&&heap.cutoff_valid&&!float_checked){
   const float coarse=mvdb::ann_l2_sq_float32_avx2(data.horizontal.data()+row*dim,query.data(),dim);
   if(coarse>heap.cutoff&&coarse<=FLT_MAX){if(stats)++stats->refined;mvdb::compact_coarse_record_reject(!filtered,mvdb::ExactPreparedKind::Stack,misses,screen_misses);continue;}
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
    auto expected=oracle(data,q,p,stride!=1);for(int v=0;v<3;++v){equal(expected,run(data,q,p,stride!=1,v));++comparisons;}}
  }
 }
 std::cout<<"{\"type\":\"fullsort\",\"comparisons\":"<<comparisons<<"}"<<std::endl;
}

__attribute__((target("avx2,fma"))) float fixed_sum(const float*a,const float*b){return mvdb::ann_l2_sq_fixed_avx2<128>(a,b);}
std::vector<uint64_t*> counter_ptrs(){
 std::vector<uint64_t*>p;
#ifdef MVDB_STAGE1_TEST_COUNTERS
 p={&::mvdb_stage1_candidate_rows,&::mvdb_stage1_full_scan_rows,&::mvdb_byte_screen_rejections};
#endif
#ifdef MVDB_STAGE2_TEST_COUNTERS
 for(auto*q:{&::mvdb_stage2_exact_simd_rows,&::mvdb_stage2_exact_certified_skips,&::mvdb_stage2_exact_screen_recoveries,&::mvdb_stage2_exact_prepared_stack_rows,&::mvdb_stage2_exact_prepared_heap_rows,&::mvdb_stage2_exact_float_query_rows})p.push_back(q);
#endif
 return p;
}
void reset_counts(){for(auto*p:counter_ptrs())*p=0;}
std::vector<uint64_t>counts(){std::vector<uint64_t>x;for(auto*p:counter_ptrs())x.push_back(*p);return x;}
size_t reference_prefix(const Data&data,const Query&q,const Code&qc,const uint32_t*p,size_t start,size_t count,uint32_t threshold,bool valid,float ft,mvdb::ExactPreparedKind kind,unsigned&misses,unsigned&screen,size_t&floats){
 for(;start<count;++start){size_t row=p?p[start]:start;if(row>=data.rows)return start;
  bool byte=scalar_integer(data.codes.data()+row*dim,qc)>threshold;
  bool refined=false;
  if(!byte&&valid&&misses<16){float sum=mvdb::ann_l2_sq_float32_avx2(data.horizontal.data()+row*dim,q.data(),dim);refined=std::isfinite(sum)&&sum>ft;}
  if(!byte&&!refined)return start;
  mvdb::compact_coarse_record_reject(p==nullptr,kind,misses,screen);
#ifdef MVDB_STAGE1_TEST_COUNTERS
  if(byte)++::mvdb_byte_screen_rejections;
#endif
  if(refined)++floats;
 }
 return start;
}
struct GuardSpan{
 void*memory;size_t bytes;char*data;
 explicit GuardSpan(size_t n){size_t page=sysconf(_SC_PAGESIZE);size_t pages=(n+page-1)/page;bytes=(pages+1)*page;memory=mmap(nullptr,bytes,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);require(memory!=MAP_FAILED,"guard allocation");char*end=static_cast<char*>(memory)+pages*page;require(mprotect(end,page,PROT_NONE)==0,"guard protection");data=end-n;}
 ~GuardSpan(){munmap(memory,bytes);}
};
void fused_checks(){
 if(!mvdb::exact_byte_dot_available()){std::cout<<"{\"type\":\"fused_checks\",\"forced_fallback\":true}"<<std::endl;return;}
 size_t checked=0,float_bits=0,byte_rejects=0,float_rejects=0;
 std::mt19937 rng(80001);
 for(size_t trial=0;trial<48;++trial){
  Data data(33);Query q;int e=std::array<int,8>{-149,-120,-20,0,20,100,120,127}[trial%8];
  for(float&v:q)v=std::ldexp(float(int(rng()%2001)-1000)/1000.f,e);
  for(size_t row=0;row<data.rows;++row)for(size_t d=0;d<dim;++d)data.horizontal[row*dim+d]=trial%3==0?q[d]:std::ldexp(float(int(rng()%2001)-1000)/1000.f,e);
  data.prepare();require(data.valid,"prefix finite preparation");Code qc;double qr;require(encode(q.data(),data.exponent,qc,qr),"prefix query encoding");
  std::array<uint8_t,dim>uq;int norm=mvdb::exact_byte_prepare_dot_query_128(qc.data(),uq.data());
  if(trial%7==0)data.horizontal[17*dim+3]=std::numeric_limits<float>::quiet_NaN(); // Deliberate nonfinite refinement fallback.
  for(size_t row=0;row<data.rows;++row){float a=fixed_sum(data.horizontal.data()+row*dim,q.data()),b=mvdb::ann_l2_sq_float32_avx2(data.horizontal.data()+row*dim,q.data(),dim);require((std::isnan(a)&&std::isnan(b))||std::memcmp(&a,&b,sizeof a)==0,"unchanged fixed sum bits");++float_bits;}
  for(size_t stride:{1,2,10,100}){
   std::vector<uint32_t>postings;for(size_t row=0;row<data.rows;row+=stride)postings.push_back(row);
   for(bool bad:{false,true}){auto pp=postings;if(bad)pp[pp.size()/2]=9999;const uint32_t*p=(stride==1&&!bad)?nullptr:pp.data();size_t count=p?pp.size():data.rows;
    for(size_t start:{size_t(0),size_t(1),count/2,count-1,count,count+1})for(uint32_t threshold:{uint32_t(0),maximum/4,maximum/2,maximum})for(float ft:{0.f,1.f,100.f,FLT_MAX})for(unsigned initial:{0U,15U,16U})for(bool valid:{false,true}){
     auto kind=trial%2?mvdb::ExactPreparedKind::Stack:mvdb::ExactPreparedKind::Heap;unsigned m1=initial,s1=16,m2=initial,s2=16;size_t f1=0,f2=0;
     reset_counts();size_t expected=reference_prefix(data,q,qc,p,start,count,threshold,valid,ft,kind,m1,s1,f1);auto expected_counts=counts();
     reset_counts();size_t actual=mvdb::diagnostic_fused_advance<true>(data.codes.data(),data.rows,uq.data(),data.corrections.data(),norm,p,start,count,threshold,kind,m2,s2,data.horizontal.data(),q.data(),valid,ft,&f2);
     require(actual==expected&&m1==m2&&s1==s2&&f1==f2,"prefix positions and miss state");require(counts()==expected_counts,"prefix counter equivalence");
     reset_counts();unsigned m3=initial,s3=16;size_t f3=0;
     auto checked_result=mvdb::diagnostic_fused_checked<true>(data.codes.data(),data.rows,uq.data(),data.corrections.data(),norm,p,start,count,threshold,kind,m3,s3,data.horizontal.data(),q.data(),valid,ft,&f3);
     bool expected_checked=expected<count&&(p?p[expected]:expected)<data.rows&&valid&&m1<16;
     require(checked_result.candidate==expected&&checked_result.float_checked==expected_checked&&m3==m1&&s3==s1&&f3==f1,"checked result position flag and state");
     require(counts()==expected_counts,"checked result counters");++checked;
     if(actual>start){float_rejects+=f2;byte_rejects+=actual-start-f2;}
    }
   }
  }
 }
 unsigned m=0,s=0;uint32_t invalid=99;
 require(mvdb::diagnostic_fused_advance<false>(nullptr,0,nullptr,nullptr,0,nullptr,0,0,0,mvdb::ExactPreparedKind::Stack,m,s,nullptr,nullptr,true,0,nullptr)==0,"empty guard");
 require(mvdb::diagnostic_fused_advance<false>(nullptr,1,nullptr,nullptr,0,&invalid,0,1,0,mvdb::ExactPreparedKind::Stack,m,s,nullptr,nullptr,true,0,nullptr)==0,"invalid first guard");
 GuardSpan codes(dim),query(dim),correction(sizeof(int32_t)),vectors(dim*sizeof(float)),fq(dim*sizeof(float));
 auto*c=reinterpret_cast<int8_t*>(codes.data);auto*u=reinterpret_cast<uint8_t*>(query.data);auto*rc=reinterpret_cast<int32_t*>(correction.data);auto*x=reinterpret_cast<float*>(vectors.data);auto*q=reinterpret_cast<float*>(fq.data);
 std::fill_n(c,dim,int8_t(0));std::fill_n(u,dim,uint8_t(128));*rc=0;std::fill_n(x,dim,1.f);std::fill_n(q,dim,0.f);
 require(mvdb::diagnostic_fused_advance<false>(c,1,u,rc,0,nullptr,0,1,0,mvdb::ExactPreparedKind::Stack,m,s,x,q,true,0,nullptr)==1,"guarded final float rejection");
 std::fill_n(u,dim,uint8_t(255));require(mvdb::diagnostic_fused_advance<false>(c,1,u,rc,128*127*127,nullptr,0,1,0,mvdb::ExactPreparedKind::Stack,m,s,nullptr,nullptr,true,0,nullptr)==1,"integer reject without float access");
 auto empty=mvdb::diagnostic_fused_checked<false>(nullptr,0,nullptr,nullptr,0,nullptr,0,0,0,mvdb::ExactPreparedKind::Stack,m,s,nullptr,nullptr,true,0,nullptr);require(empty.candidate==0&&!empty.float_checked,"checked empty");
 auto invalid_first=mvdb::diagnostic_fused_checked<false>(nullptr,1,nullptr,nullptr,0,&invalid,0,1,0,mvdb::ExactPreparedKind::Stack,m,s,nullptr,nullptr,true,0,nullptr);require(invalid_first.candidate==0&&!invalid_first.float_checked,"checked invalid first");
 std::fill_n(u,dim,uint8_t(128));
 for(float threshold:{0.f,128.f,FLT_MAX}){
  m=s=0;auto result=mvdb::diagnostic_fused_checked<false>(c,1,u,rc,0,nullptr,0,1,0,mvdb::ExactPreparedKind::Stack,m,s,x,q,true,threshold,nullptr);
  require(result.candidate==(threshold<128.f?1U:0U)&&result.float_checked==(threshold>=128.f),"guarded survivor flag and strict tie");
 }
 require(float_rejects>1000&&byte_rejects>1000,"both stages exercised");
 std::cout<<"{\"type\":\"fused_checks\",\"prefix_checks\":"<<checked<<",\"float_bits\":"<<float_bits<<",\"byte_rejections\":"<<byte_rejects<<",\"float_rejections\":"<<float_rejects<<",\"guard_cases\":9}"<<std::endl;
}

}
int main(){if(!mvdb::exact_byte_state_ok())return 77;diagnostic::fused_checks();diagnostic::fullsort_checks();}
