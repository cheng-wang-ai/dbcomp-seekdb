// Compile twice with -I pointing at candidate / immutable baseline src.
// Compare complete binary transcripts, not just hashes. Includes real lexer.
#include "sql.cpp"
#include <iostream>
#include <cstring>
#include <random>
#include <sys/mman.h>
#include <unistd.h>

namespace {
size_t cases = 0;
void number(uint64_t n) {
    for (unsigned i = 0; i < 8; ++i) std::cout.put(static_cast<char>(n >> (8 * i)));
}
void text(std::string_view s) {
    number(s.size());
    std::cout.write(s.data(), static_cast<std::streamsize>(s.size()));
}
void run(std::string_view sql) {
    number(cases++);
    mvdb::Lexer lexer(sql);
    try {
        while (true) {
            auto token = lexer.next();
            number(static_cast<uint64_t>(token.kind));
            number(token.position);
            number(token.text.owned());
            const auto view = token.text.view();
            if (!token.text.owned() && view.data() != nullptr) {
                // Every borrowed token must remain inside the input view.
                if (view.data() < sql.data() || view.data() > sql.data() + sql.size() ||
                    view.size() > static_cast<size_t>(sql.data() + sql.size() - view.data())) {
                    std::cerr << "invalid borrowed view\n"; std::exit(2);
                }
                number(static_cast<uint64_t>(view.data() - sql.data()));
            } else number(UINT64_MAX);
            text(view);
            if (token.kind == mvdb::TokKind::End) break;
        }
        number(0);
    } catch (const mvdb::DbError &e) {
        number(UINT64_MAX);text(e.code);text(e.what());number(lexer.failed());
    }
}
}
int main() {
    std::ios::sync_with_stdio(false);
    for (char q : {'\'', '"', '`'}) {
        for (size_t length = 0; length <= 600; ++length) {
            const std::string plain(length, 'x');
            run(std::string(1,q)+plain+q);
            run(std::string(1,q)+plain);
            run("SELECT "+std::string(1,q)+plain+q+", 'next' FROM t;");
            for (size_t at : {size_t(0), length/2, length}) {
                auto body = plain;body.insert(at, "\\'\\0\\n\\z");
                run(std::string(1,q)+body+q);
                body = plain;body.insert(at, std::string(2,q));
                run(std::string(1,q)+body+q);
            }
        }
        for (size_t length : {4095,4096,4097,65535,65536}) {
            std::string body(length,'x');run(std::string(1,q)+body+q);
            for(size_t i=0;i+1<body.size();i+=2){body[i]='\\';body[i+1]='a';}
            run(std::string(1,q)+body+q);run(std::string(1,q)+body);
        }
    }
    std::mt19937_64 rng(20261113012ULL);
    for (size_t i=0;i<30000;++i) {
        const char q = "'\"`"[rng()%3];
        std::string body(rng()%1025,'x');
        for(char &c:body) c=static_cast<char>(rng()%256);
        run(std::string(1,q)+body+(i%3 ? std::string(1,q) : std::string()));
    }
    const size_t page=static_cast<size_t>(sysconf(_SC_PAGESIZE));
    void *mapping=mmap(nullptr,page*2,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    if(mapping==MAP_FAILED || mprotect(static_cast<char *>(mapping)+page,page,PROT_NONE)) return 3;
    for(size_t n=1;n<=page;++n) {
        char *start=static_cast<char *>(mapping)+page-n;
        std::memset(start,'x',n);start[0]='\'';
        run(std::string_view(start,n));
        if(n>1){start[n-1]='\'';run(std::string_view(start,n));start[n-1]='\\';run(std::string_view(start,n));}
    }
    munmap(mapping,page*2);
    std::cerr << "cases=" << cases << "\n";
    return std::cout.good()?0:4;
}
