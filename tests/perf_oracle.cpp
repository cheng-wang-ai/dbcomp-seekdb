// Independent exhaustive float32-storage / binary64-distance oracle.
// No database headers, algorithms, caches, indexes or dependencies are used.
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <queue>
#include <stdexcept>
#include <utility>
#include <vector>

static uint64_t integer(std::istream &in, unsigned bytes) {
    uint64_t v = 0;
    for (unsigned i = 0; i < bytes; ++i) {
        int ch = in.get();
        if (ch == EOF) throw std::runtime_error("truncated oracle input");
        v |= uint64_t(static_cast<unsigned char>(ch)) << (8 * i);
    }
    return v;
}
static float scalar(std::istream &in) {
    uint32_t bits = static_cast<uint32_t>(integer(in, 4));
    float value;
    std::memcpy(&value, &bits, 4);
    if (!std::isfinite(value)) throw std::runtime_error("nonfinite oracle input");
    return value;
}
int main(int argc, char **argv) {
    try {
        if (argc != 2) throw std::runtime_error("usage: perf_oracle input.bin");
        std::ifstream in(argv[1], std::ios::binary);
        char magic[8];
        in.read(magic, 8);
        if (!in || std::memcmp(magic, "MVDBPF01", 8))
            throw std::runtime_error("bad oracle header");
        const auto n = integer(in, 4), dim = integer(in, 4);
        const auto queries = integer(in, 4), k = integer(in, 4);
        if (!dim || dim > 65536 || n > 1000000 || queries > 100000 || !k || k > 1000000)
            throw std::runtime_error("invalid oracle shape");
        std::vector<int64_t> ids(n);
        std::vector<bool> keep(n);
        std::vector<float> vectors(n * dim), q(dim);
        for (size_t i = 0; i < n; ++i) {
            uint64_t bits = integer(in, 8);
            std::memcpy(&ids[i], &bits, 8);
            keep[i] = integer(in, 1) != 0;
            for (size_t j = 0; j < dim; ++j) vectors[i * dim + j] = scalar(in);
        }
        std::cout << std::setprecision(17) << '[';
        for (size_t t = 0; t < queries; ++t) {
            bool filtered = integer(in, 1) != 0;
            for (auto &v : q) v = scalar(in);
            std::priority_queue<std::pair<double, int64_t>> top;
            for (size_t i = 0; i < n; ++i) {
                if (filtered && !keep[i]) continue;
                double sum = 0;
                for (size_t j = 0; j < dim; ++j) {
                    double d = double(vectors[i * dim + j]) - double(q[j]);
                    sum += d * d;
                }
                std::pair<double, int64_t> item{std::sqrt(sum), ids[i]};
                if (top.size() < k) top.push(item);
                else if (item < top.top()) { top.pop(); top.push(item); }
            }
            std::vector<std::pair<double, int64_t>> result;
            while (!top.empty()) { result.push_back(top.top()); top.pop(); }
            std::reverse(result.begin(), result.end());
            if (t) std::cout << ',';
            std::cout << '[';
            for (size_t i = 0; i < result.size(); ++i) {
                if (i) std::cout << ',';
                std::cout << '[' << result[i].second << ',' << result[i].first << ']';
            }
            std::cout << ']';
        }
        if (in.peek() != EOF) throw std::runtime_error("trailing oracle input");
        std::cout << "]\n";
    } catch (const std::exception &e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
