#ifndef PRODUCT_UTF8_SOURCE
#error "PRODUCT_UTF8_SOURCE must name the production ob_ctype_utf8.cc"
#endif

#include PRODUCT_UTF8_SOURCE

#include <array>
#include <cassert>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <iostream>
#include <random>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace
{

using Pair = std::pair<std::string, std::string>;

const unsigned char *bytes(const std::string &value)
{
  return reinterpret_cast<const unsigned char *>(value.data());
}

const ObCharsetInfo &general_ci_charset()
{
  static const ObCharsetInfo charset = [] {
    ObCharsetInfo value{};
    value.state = OB_CS_CI;
    value.caseinfo = &ob_unicase_default;
    return value;
  }();
  return charset;
}

std::array<int32_t, 4> compare_all(const Pair &pair)
{
  const ObCharsetInfo &charset = general_ci_charset();
  return {
      ob_strnncoll_utf8mb4(&charset, bytes(pair.first), pair.first.size(),
                          bytes(pair.second), pair.second.size(), false),
      ob_strnncoll_utf8mb4(&charset, bytes(pair.first), pair.first.size(),
                          bytes(pair.second), pair.second.size(), true),
      ob_strnncollsp_utf8mb4(&charset, bytes(pair.first), pair.first.size(),
                            bytes(pair.second), pair.second.size(), false),
      ob_strnncollsp_utf8mb4(&charset, bytes(pair.first), pair.first.size(),
                            bytes(pair.second), pair.second.size(), true),
  };
}

void append_curated(std::vector<Pair> &pairs)
{
  const std::vector<std::string> values = {
      "", " ", "  ", "a", "A", "a ", "a  ", "a b", "a!", "z", "Z",
      "\x00", "\x00 ", "\x01", "\x1f", "\x7f", "\x80", "\xc0", "\xc1",
      "\xc2", "\xc2\xa0", "\xdf\xbf", "\xe0", "\xe0\xa0", "\xe0\xa0\x80",
      "\xed\xa0\x80", "\xef\xbf\xbf", "\xf0", "\xf0\x90\x80", "\xf0\x90\x80\x80",
      "\xf4\x8f\xbf\xbf", "\xf4\x90\x80\x80", "\xff",
      "caf\xc3\xa9", "CAF\xc3\x89", "stra\xc3\x9f" "e", "STRASSE",
      "\xe4\xb8\xad\xe6\x96\x87", "\xe5\x85\xa8\xe6\x96\x87\xe7\xb4\xa2\xe5\xbc\x95",
      "OceanBase \xe7\xa8\xb3\xe5\xae\x9a database", "\xf0\x9f\x98\x80", "\xf0\x9f\x98\x81",
  };
  for (const auto &left : values) {
    for (const auto &right : values) {
      pairs.emplace_back(left, right);
    }
  }
  for (size_t length : {1U, 2U, 7U, 31U, 255U, 4095U}) {
    std::string prefix(length, 'a');
    pairs.emplace_back(prefix, prefix);
    pairs.emplace_back(prefix + "b", prefix + "c");
    pairs.emplace_back(prefix, prefix + " ");
    pairs.emplace_back(prefix + " ", prefix);
    pairs.emplace_back(prefix, prefix + "\xe4\xb8\xad");
  }
}

void append_single_byte_pairs(std::vector<Pair> &pairs)
{
  for (unsigned int left = 0; left <= 0xff; ++left) {
    for (unsigned int right = 0; right <= 0xff; ++right) {
      pairs.emplace_back(std::string(1, static_cast<char>(left)),
                         std::string(1, static_cast<char>(right)));
    }
  }
}

void append_random_pairs(std::vector<Pair> &pairs, const size_t count)
{
  std::mt19937_64 random(0x56f7b8cd9a13ULL);
  std::uniform_int_distribution<size_t> length(0, 96);
  std::uniform_int_distribution<unsigned int> byte(0, 255);
  for (size_t index = 0; index < count; ++index) {
    Pair pair;
    pair.first.resize(length(random));
    pair.second.resize(length(random));
    for (char &value : pair.first) value = static_cast<char>(byte(random));
    for (char &value : pair.second) value = static_cast<char>(byte(random));
    if (index % 8 == 0) {
      const size_t common = std::min(pair.first.size(), pair.second.size());
      std::memcpy(pair.second.data(), pair.first.data(), common);
    }
    pairs.push_back(std::move(pair));
  }
}

std::vector<Pair> differential_corpus()
{
  std::vector<Pair> pairs;
  pairs.reserve(170000);
  append_curated(pairs);
  append_single_byte_pairs(pairs);
  append_random_pairs(pairs, 100000);
  return pairs;
}

std::vector<Pair> benchmark_corpus(const std::string_view category)
{
  std::vector<Pair> pairs;
  pairs.reserve(512);
  for (size_t index = 0; index < 512; ++index) {
    if (category == "ascii") {
      const std::string prefix(20 + index % 24, 'a');
      pairs.emplace_back(prefix + "Database" + std::to_string(index),
                         prefix + "database" + std::to_string(index + 1));
    } else if (category == "cjk") {
      std::string prefix;
      for (size_t repeat = 0; repeat < index % 16; ++repeat) {
        prefix += "\xe4\xb8\xad";
      }
      pairs.emplace_back("\xe5\x85\xa8\xe6\x96\x87\xe7\xb4\xa2\xe5\xbc\x95" + prefix + "A",
                         "\xe5\x85\xa8\xe6\x96\x87\xe7\xb4\xa2\xe5\xbc\x95" + prefix + "B");
    } else if (category == "mixed") {
      const std::string prefix(index % 24, 'x');
      pairs.emplace_back(prefix + "OceanBase \xe7\xa8\xb3\xe5\xae\x9a database \xf0\x9f\x98\x80",
                         prefix + "oceanbase \xe7\xa8\xb3\xe5\xae\x9a Database \xf0\x9f\x98\x81");
    } else if (category == "long-prefix") {
      const std::string prefix(256 + index % 64, 'a');
      pairs.emplace_back(prefix + "b", prefix + "c");
    } else if (category == "invalid") {
      const std::string prefix(index % 32, 'a');
      pairs.emplace_back(prefix + "\xf0\x90", prefix + "\xf0\x91");
    } else {
      std::cerr << "unknown benchmark category\n";
      std::exit(2);
    }
  }
  return pairs;
}

int dump_results(const char *path)
{
  const auto pairs = differential_corpus();
  std::ofstream output(path, std::ios::binary | std::ios::trunc);
  if (!output.good()) {
    std::cerr << "failed to open differential output\n";
    return 1;
  }
  for (const auto &pair : pairs) {
    const auto result = compare_all(pair);
    output.write(reinterpret_cast<const char *>(result.data()), sizeof(result));
  }
  const std::streamoff expected_bytes =
      static_cast<std::streamoff>(pairs.size() * sizeof(std::array<int32_t, 4>));
  const std::streamoff written_bytes = output.tellp();
  output.close();
  if (!output.good() || written_bytes != expected_bytes) {
    std::cerr << "failed to write complete differential output\n";
    return 1;
  }
  std::cout << "comparisons=" << pairs.size() * 4 << '\n';
  return 0;
}

int benchmark(const std::string_view category, const size_t iterations)
{
  const auto pairs = benchmark_corpus(category);
  volatile int64_t checksum = 0;
  const auto started = std::chrono::steady_clock::now();
  for (size_t iteration = 0; iteration < iterations; ++iteration) {
    const auto &pair = pairs[iteration % pairs.size()];
    const auto result = compare_all(pair);
    checksum = checksum + result[0] + result[1] + result[2] + result[3];
  }
  const auto elapsed = std::chrono::duration_cast<std::chrono::nanoseconds>(
      std::chrono::steady_clock::now() - started).count();
  std::cout << "category=" << category << " iterations=" << iterations
            << " elapsed_ns=" << elapsed << " checksum=" << checksum << '\n';
  return 0;
}

int benchmark_extra(const std::string_view operation, const size_t iterations)
{
  const ObCharsetInfo &charset = general_ci_charset();
  const auto pairs = benchmark_corpus("mixed");
  volatile uint64_t checksum = 0;
  const auto started = std::chrono::steady_clock::now();
  for (size_t iteration = 0; iteration < iterations; ++iteration) {
    const std::string &input = pairs[iteration % pairs.size()].first;
    if (operation == "hash") {
      unsigned long first = 1;
      unsigned long second = 4;
      ob_hash_sort_utf8mb4(&charset, bytes(input), input.size(), &first, &second, true, nullptr);
      checksum = checksum + first + second;
    } else if (operation == "thunk") {
      const unsigned char *cursor = bytes(input);
      const unsigned char *end = cursor + input.size();
      ob_wc_t codepoint = 0;
      while (cursor < end) {
        const int length = ob_mb_wc_utf8mb4_thunk(&charset, &codepoint, cursor, end);
        if (length <= 0) break;
        cursor += length;
        checksum = checksum + codepoint;
      }
    } else {
      std::cerr << "unknown extra benchmark operation\n";
      return 2;
    }
  }
  const auto elapsed = std::chrono::duration_cast<std::chrono::nanoseconds>(
      std::chrono::steady_clock::now() - started).count();
  std::cout << "category=" << operation << " iterations=" << iterations
            << " elapsed_ns=" << elapsed << " checksum=" << checksum << '\n';
  return 0;
}

} // namespace

int main(int argc, char **argv)
{
  if (argc == 3 && std::string_view(argv[1]) == "--dump") {
    return dump_results(argv[2]);
  }
  if (argc == 4 && std::string_view(argv[1]) == "--bench") {
    return benchmark(argv[2], std::stoull(argv[3]));
  }
  if (argc == 4 && std::string_view(argv[1]) == "--bench-extra") {
    return benchmark_extra(argv[2], std::stoull(argv[3]));
  }
  std::cerr << "usage: test --dump output | --bench category iterations | "
               "--bench-extra operation iterations\n";
  return 2;
}
