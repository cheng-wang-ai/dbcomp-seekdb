// Actual Database lifecycle/budget test. Build with MVDB_STAGE1_TEST_COUNTERS.
#include "db.h"
#include <algorithm>
#include <array>
#include <cmath>
#include <cstring>
#include <filesystem>
#include <iomanip>
#include <iostream>
#include <map>
#include <sstream>
extern "C" {
extern uint64_t mvdb_byte_screen_queries;
extern uint64_t mvdb_byte_screen_rejections;
extern int mvdb_test_byte_alloc_fail;
extern int mvdb_test_byte_dot_alloc_fail;
extern uint64_t mvdb_byte_dot_queries;
}
namespace {
constexpr size_t D=128;
using Vec=std::array<float,D>;
struct Row{int cat,other;Vec v;};
using Model=std::map<int64_t,Row>;
size_t queries=0;
void check(bool yes,const char*why){if(!yes){std::cerr<<"FAIL "<<why<<'\n';std::abort();}}
std::string vec(const Vec&v){std::ostringstream s;s<<std::setprecision(9)<<'[';for(size_t d=0;d<D;++d){if(d)s<<',';s<<v[d];}s<<']';return s.str();}
void fill(mvdb::Database&db,const std::string&table,Model&m,float shift){
 db.execute("CREATE TABLE "+table+" (id BIGINT PRIMARY KEY, cat BIGINT, other BIGINT, v VECTOR(128));","exact");
 for(int start=0;start<4096;start+=100){std::string sql="INSERT INTO "+table+" VALUES ";for(int i=start;i<std::min(start+100,4096);++i){Row row;row.cat=i%2;row.other=i%3;for(size_t d=0;d<D;++d)row.v[d]=(int((i*73+d*37+(i*d)%101)%251)-125)/64.f+shift;m.emplace(i,row);if(i!=start)sql+=',';sql+='('+std::to_string(i)+','+std::to_string(row.cat)+','+std::to_string(row.other)+",'"+vec(row.v)+"')";}db.execute(sql+';',"exact");}
}
void query(mvdb::Database&db,const std::string&table,const Model&m,const Vec&q,size_t k=10,int filter=0){
 static const char*where[]={""," WHERE cat=0"," WHERE cat=1"," WHERE cat=1 AND other=1"," WHERE id<2048"};
 auto result=db.execute("SELECT id,L2_DISTANCE(v,'"+vec(q)+"') AS distance FROM "+table+where[filter]+" ORDER BY distance,id LIMIT "+std::to_string(k)+";","exact");
 std::vector<std::pair<double,int64_t>>want;
 for(const auto&[id,row]:m){if((filter==1&&row.cat!=0)||(filter==2&&row.cat!=1)||(filter==3&&(row.cat!=1||row.other!=1))||(filter==4&&id>=2048))continue;double sum=0;for(size_t d=0;d<D;++d){double x=double(row.v[d])-double(q[d]);sum+=x*x;}want.emplace_back(std::sqrt(sum),id);}
 std::sort(want.begin(),want.end());want.resize(std::min(k,want.size()));check(result.rows.size()==want.size(),"result count");
 for(size_t i=0;i<want.size();++i){check(result.rows[i][0].integer==want[i].second,"result PK/tie");check(result.rows[i][1].kind==mvdb::OutValue::Kind::Double,"double distance kind");check(std::memcmp(&result.rows[i][1].real,&want[i].first,sizeof(double))==0,"ordered double distance bits");}++queries;
}
void warm(mvdb::Database&db,const std::string&t,const Model&m,const Vec&q,bool codes,size_t k=10,int f=0){
 for(int i=0;i<64;++i){query(db,t,m,q,k,f);if(codes?db.test_byte_codes_valid():db.test_compact_valid())return;}check(false,"cache did not warm within bounded queries");
}
}
int main(int argc,char**argv){
 bool dot_expected=false;
#if defined(__x86_64__) && !defined(MVDB_STAGE2_TEST_FORCE_AVX2_ONLY)
 __builtin_cpu_init();dot_expected=__builtin_cpu_supports("avx512f")&&__builtin_cpu_supports("avx512bw")&&__builtin_cpu_supports("avx512vl")&&__builtin_cpu_supports("avx512vnni");
#endif
 if(argc!=2)return 2;std::filesystem::create_directories(argv[1]);mvdb::Database db(argv[1]);db.open();Model t,u;fill(db,"t",t,0);fill(db,"u",u,.25f);Vec q{};
 warm(db,"t",t,q,false,65);check(!db.test_byte_codes_attempted(),"K65 skips preparation");size_t base=db.test_compact_bytes();
 warm(db,"t",t,q,true);check(db.test_byte_codes_bytes()==t.size()*D,"code capacity exact");check(db.test_compact_bytes()==base+t.size()*D+db.test_byte_dot_bytes(),"installed byte and dot charge");check(db.test_byte_dot_bytes()==(dot_expected?t.size()*sizeof(int32_t):0),"dot actual capacity charge");check((mvdb_byte_dot_queries>0)==dot_expected,"actual product dot feature dispatch");check(mvdb_byte_screen_queries>0&&mvdb_byte_screen_rejections>0,"actual production rejection path");
 size_t dotbytes=db.test_byte_dot_bytes();size_t codes=db.test_byte_codes_bytes(),before=db.test_compact_bytes();uint64_t used=mvdb_byte_screen_queries;
 query(db,"t",t,q,10,1);check(db.test_byte_codes_valid()&&db.test_byte_codes_bytes()==codes,"scalar extension preserves codes");check(db.test_byte_dot_bytes()==dotbytes,"scalar extension preserves corrections");check(db.test_compact_bytes()>before,"scalar extension retains plus adds charge");check(mvdb_byte_screen_queries>used,"2048 candidate gate active");
 used=mvdb_byte_screen_queries;query(db,"t",t,q,65);query(db,"t",t,q,10,4);query(db,"t",t,q,10,3);check(mvdb_byte_screen_queries==used,"large K/residual/sparse gate fallback");
 Vec far{};far[0]=1e20f;used=mvdb_byte_screen_queries;query(db,"t",t,far);check(mvdb_byte_screen_queries==used,"unencodable query fallback");check(db.test_byte_codes_valid(),"fallback preserves sidecar");
 size_t tbytes=db.test_compact_bytes();warm(db,"u",u,q,true);check(db.test_compact_stashed_bytes()>=tbytes,"stashed code charge");query(db,"t",t,q);check(db.test_byte_codes_valid(),"stashed restore codes");check(db.test_byte_dot_bytes()==dotbytes,"stashed restore corrections");check(db.test_compact_bytes()+db.test_compact_stashed_bytes()<=16U*1024*1024,"shared budget including both sidecars");
 db.execute("UPDATE t SET cat=1 WHERE id=0;","exact");t.at(0).cat=1;check(!db.test_byte_codes_valid(),"update invalidates active codes");check(db.test_byte_dot_bytes()==0&&!db.test_byte_dot_attempted(),"update clears correction and memo");
 used=mvdb_byte_screen_queries;warm(db,"t",t,q,false,10,1);query(db,"t",t,q,10,1);check(!db.test_byte_codes_attempted()&&mvdb_byte_screen_queries==used,"2047 candidate gate fallback");
 warm(db,"t",t,q,true,10,2);check(db.test_byte_codes_valid(),"2049 candidate activation");
 db.execute("BEGIN;","exact");Row inserted{0,0,{}};db.execute("INSERT INTO t VALUES(5000,0,0,'"+vec(inserted.v)+"');","exact");Model tx=t;tx.emplace(5000,inserted);used=mvdb_byte_screen_queries;query(db,"t",tx,q);check(mvdb_byte_screen_queries==used,"transaction bypass");db.execute("ROLLBACK;","exact");warm(db,"t",t,q,true);
 db.execute("UPDATE t SET v='"+vec(q)+"' WHERE id=1;","exact");t.at(1).v=q;check(!db.test_byte_codes_valid(),"vector update invalidates");warm(db,"t",t,q,true);
 db.execute("DELETE FROM t WHERE id=2;","exact");t.erase(2);check(!db.test_byte_codes_valid(),"delete invalidates");warm(db,"t",t,q,true);
 db.execute("BEGIN;","exact");db.execute("INSERT INTO t VALUES(5000,0,0,'"+vec(inserted.v)+"');","exact");db.execute("COMMIT;","exact");t.emplace(5000,inserted);warm(db,"t",t,q,true);
 // Measure the exact current base view with no sidecar, then allow one byte
 // less than its declared code+scratch construction requirement.
 db.test_set_compact_budget(0);warm(db,"t",t,q,false,65);base=db.test_compact_bytes();codes=t.size()*D;
 db.test_set_compact_budget(base+codes+1023);warm(db,"t",t,q,false,65);check(db.test_compact_bytes()==base,"same fresh base accounting");query(db,"t",t,q);check(db.test_byte_codes_attempted()&&!db.test_byte_codes_valid(),"budget miss fallback");check(db.test_compact_bytes()==base&&db.test_byte_codes_bytes()==0,"budget miss no hidden allocation");
 db.test_set_compact_budget(0);warm(db,"t",t,q,false,65);base=db.test_compact_bytes();mvdb_test_byte_alloc_fail=1;query(db,"t",t,q);check(mvdb_test_byte_alloc_fail==0,"injected allocation failure reached");check(db.test_compact_valid()&&!db.test_byte_codes_valid()&&db.test_compact_bytes()==base,"allocation failure preserves base");query(db,"t",t,q);check(db.test_byte_codes_bytes()==0,"failed preparation memo");
 if(dot_expected){
  db.test_set_compact_budget(0);warm(db,"t",t,q,false,65);base=db.test_compact_bytes();codes=t.size()*D;
  db.test_set_compact_budget(base+codes+1024);warm(db,"t",t,q,false,65);used=mvdb_byte_dot_queries;query(db,"t",t,q);
  check(db.test_byte_codes_valid()&&db.test_byte_dot_attempted()&&db.test_byte_dot_bytes()==0,"correction budget falls back to existing byte codes");
  check(db.test_compact_bytes()==base+codes&&mvdb_byte_dot_queries==used,"no uncharged correction allocation");
  query(db,"t",t,q);check(db.test_byte_dot_bytes()==0,"correction budget miss memoized");
  db.test_set_compact_budget(0);warm(db,"t",t,q,false,65);base=db.test_compact_bytes();mvdb_test_byte_dot_alloc_fail=1;used=mvdb_byte_dot_queries;query(db,"t",t,q);
  check(mvdb_test_byte_dot_alloc_fail==0&&db.test_byte_dot_attempted(),"correction allocation failure reached");
  check(db.test_byte_codes_valid()&&db.test_byte_dot_bytes()==0&&db.test_compact_bytes()==base+codes&&mvdb_byte_dot_queries==used,"correction failure preserves AVX2 byte view");
  mvdb_test_byte_dot_alloc_fail=1;query(db,"t",t,q);check(mvdb_test_byte_dot_alloc_fail==1,"correction failed allocation not retried");mvdb_test_byte_dot_alloc_fail=0;
 }
 db.close();db.open();check(db.test_byte_dot_bytes()==0&&!db.test_byte_dot_attempted(),"restart has no stale correction");check(!db.test_byte_codes_valid(),"restart has no stale derived data");warm(db,"t",t,q,true);warm(db,"u",u,q,true);db.close();
 std::cout<<"PASS byte lifecycle queries="<<queries<<" screened_queries="<<mvdb_byte_screen_queries<<" dot_queries="<<mvdb_byte_dot_queries<<" certified_rejections="<<mvdb_byte_screen_rejections<<"\n";
}
