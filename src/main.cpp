#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <string>
#include <string_view>
#include <sys/types.h>
#include <unistd.h>
#include <vector>

#include "db.h"
#include "json.h"
#include "util.h"

#ifdef MVDB_STAGE8_TEST_GETLINE
// Test-only seam: a specially linked harness replaces only the getline call
// site so the real EINTR retry branch in main is exercised without signals or
// LD_PRELOAD.  Production builds never define this macro.
extern "C" ssize_t mvdb_stage8_test_getline(char **lineptr, size_t *capacity,
                                            FILE *stream);
#endif

#ifdef MVDB_STAGE8_TEST_WRITE
// Test-only seam: a specially linked harness replaces only the stdout write
// syscall so the real send_line partial/EINTR/error loop is exercised without
// LD_PRELOAD.  Production builds never define this macro.
extern "C" ssize_t mvdb_stage8_test_write(int fd, const void *data,
                                          size_t size);
#endif

namespace {

using namespace mvdb;

ssize_t read_request_line(char *&line_buffer, size_t &line_capacity) {
    for (;;) {
        errno = 0;
#ifdef MVDB_STAGE8_TEST_GETLINE
        const ssize_t got =
            mvdb_stage8_test_getline(&line_buffer, &line_capacity, stdin);
#else
        const ssize_t got = ::getline(&line_buffer, &line_capacity, stdin);
#endif
        if (got >= 0) return got;
        if (!std::feof(stdin) && errno == EINTR) {
            // A signal interrupted the read before any bytes were consumed.
            // Clear the stream state and retry the same request.
            std::clearerr(stdin);
            continue;
        }
        return -1;
    }
}

void append_out_value(std::string &out, const OutValue &value) {
    switch (value.kind) {
        case OutValue::Kind::Integer:
            append_int(out, value.integer);
            break;
        case OutValue::Kind::String:
            append_json_string(out, value.text);
            break;
        case OutValue::Kind::Float:
            append_float(out, value.number);
            break;
        case OutValue::Kind::Double:
            append_double(out, value.real);
            break;
        case OutValue::Kind::Vector:
            out.push_back('[');
            for (size_t i = 0; i < value.vector.size(); ++i) {
                if (i != 0) out.push_back(',');
                append_float(out, value.vector[i]);
            }
            out.push_back(']');
            break;
    }
}

void send_line(const std::string &line) {
    constexpr size_t kMaxWrite =
        static_cast<size_t>(std::numeric_limits<ssize_t>::max());
    size_t offset = 0;
    while (offset < line.size()) {
        const size_t remaining = line.size() - offset;
        const size_t request = remaining < kMaxWrite ? remaining : kMaxWrite;
#ifdef MVDB_STAGE8_TEST_WRITE
        const ssize_t wrote =
            mvdb_stage8_test_write(STDOUT_FILENO, line.data() + offset,
                                   request);
#else
        const ssize_t wrote =
            ::write(STDOUT_FILENO, line.data() + offset, request);
#endif
        if (wrote > 0) {
            offset += static_cast<size_t>(wrote);
            continue;
        }
        if (wrote == 0) std::exit(1);
        if (errno == EINTR) continue;
        std::exit(1);
    }
}

void append_error(std::string &out, std::string_view id_raw,
                  std::string_view code, std::string_view message) {
    const std::string_view id =
        id_raw.empty() ? std::string_view("null") : id_raw;
    out += "{\"id\":";
    out.append(id.data(), id.size());
    out += ",\"ok\":false,\"error\":{\"code\":";
    append_json_string(out,
                       code.empty() ? std::string_view("internal_error") : code);
    out += ",\"message\":";
    append_json_string(out, message);
    out += "}}\n";
}

void append_success(std::string &out, std::string_view id_raw,
                    const ExecResult &result) {
    const std::string_view id =
        id_raw.empty() ? std::string_view("null") : id_raw;
    out += "{\"id\":";
    out.append(id.data(), id.size());
    out += ",\"ok\":true";
    if (result.has_affected) {
        out += ",\"affected_rows\":";
        append_int(out, result.affected);
    }
    if (result.has_columns) {
        out += ",\"columns\":[";
        for (size_t i = 0; i < result.columns.size(); ++i) {
            if (i != 0) out.push_back(',');
            append_json_string(out, result.columns[i]);
        }
        out += "],\"rows\":[";
        for (size_t r = 0; r < result.rows.size(); ++r) {
            if (r != 0) out.push_back(',');
            out.push_back('[');
            const auto &row = result.rows[r];
            for (size_t c = 0; c < row.size(); ++c) {
                if (c != 0) out.push_back(',');
                append_out_value(out, row[c]);
            }
            out.push_back(']');
        }
        out += ']';
    }
    out += "}\n";
}

struct LineBufferGuard {
    explicit LineBufferGuard(char *&buffer) : buffer_(buffer) {}
    ~LineBufferGuard() {
        std::free(buffer_);
        buffer_ = nullptr;
    }
    char *&buffer_;
};

void print_usage(const char *program) {
    std::fprintf(stderr,
                 "usage: %s [--data-dir PATH]\n"
                 "MiniVectorDB reads JSONL requests on stdin and writes JSONL "
                 "responses on stdout. Data is stored under /data by default.\n",
                 program);
}

}  // namespace

#ifdef MVDB_STAGE8_TEST_WRITE
extern "C" void mvdb_stage8_test_send_line(const char *data, size_t size) {
    send_line(std::string(data, size));
}
#endif

int main(int argc, char **argv) {
    std::string data_dir = "/data";
    for (int i = 1; i < argc; ++i) {
        std::string arg = argv[i];
        if (arg == "--data-dir") {
            if (i + 1 >= argc) {
                print_usage(argv[0]);
                return 2;
            }
            data_dir = argv[++i];
        } else if (arg.rfind("--data-dir=", 0) == 0) {
            data_dir = arg.substr(std::strlen("--data-dir="));
        } else if (arg == "--help" || arg == "-h") {
            print_usage(argv[0]);
            return 0;
        } else {
            std::fprintf(stderr, "unknown argument: %s\n", arg.c_str());
            print_usage(argv[0]);
            return 2;
        }
    }

    Database database(data_dir);
    try {
        database.open();
    } catch (const DbError &error) {
        std::fprintf(stderr, "startup failed [%s]: %s\n", error.code.c_str(),
                     error.what());
        return 1;
    } catch (const std::exception &error) {
        std::fprintf(stderr, "startup failed: %s\n", error.what());
        return 1;
    }

    std::string out_buf;
    out_buf.reserve(4096);
    out_buf.assign("{\"type\":\"ready\"}\n");
    send_line(out_buf);
    out_buf.clear();

    char *line_buffer = nullptr;
    size_t line_capacity = 0;
    LineBufferGuard line_guard(line_buffer);
    JsonRequest request;
    std::string parse_error;
    ssize_t got = 0;
    while ((got = read_request_line(line_buffer, line_capacity)) != -1) {
        size_t line_length = static_cast<size_t>(got);
        if (line_length > 0 && line_buffer[line_length - 1] == '\n') {
            --line_length;
        }
        if (line_length > 0 && line_buffer[line_length - 1] == '\r') {
            --line_length;
        }
        if (line_length > 64U * 1024U * 1024U) {
            out_buf.clear();
            append_error(out_buf, "null", "invalid_request",
                         "request line is too large");
            send_line(out_buf);
            continue;
        }
        std::string_view line(line_buffer, line_length);
        if (!parse_json_request(line, request, parse_error)) {
            out_buf.clear();
            append_error(out_buf, "null", "invalid_request", parse_error);
            send_line(out_buf);
            continue;
        }
        std::string_view id_raw = request.has_id
                                      ? std::string_view(request.id_raw)
                                      : std::string_view("null");
        try {
            if (request.op == "shutdown") {
                database.close();
                out_buf.clear();
                const std::string_view id =
                    id_raw.empty() ? std::string_view("null") : id_raw;
                out_buf += "{\"id\":";
                out_buf.append(id.data(), id.size());
                out_buf += ",\"ok\":true}\n";
                send_line(out_buf);
                return 0;
            }
            if (request.op != "execute") {
                out_buf.clear();
                append_error(out_buf, id_raw, "unsupported_op",
                             "unsupported operation");
                send_line(out_buf);
                continue;
            }
            if (!request.has_sql) {
                out_buf.clear();
                append_error(out_buf, id_raw, "invalid_request",
                             "missing sql field");
                send_line(out_buf);
                continue;
            }
            static const std::string exact_mode = "exact";
            const std::string &mode =
                request.has_mode ? request.search_mode : exact_mode;
            ExecResult result = database.execute(request.sql, mode);
            out_buf.clear();
            append_success(out_buf, id_raw, result);
            send_line(out_buf);
        } catch (const DbError &error) {
            out_buf.clear();
            append_error(out_buf, id_raw, error.code, error.what());
            send_line(out_buf);
        } catch (const std::exception &error) {
            std::fprintf(stderr, "internal error: %s\n", error.what());
            out_buf.clear();
            append_error(out_buf, id_raw, "internal_error", error.what());
            send_line(out_buf);
        }
    }

    try {
        database.close();
    } catch (const DbError &error) {
        std::fprintf(stderr, "shutdown failed [%s]: %s\n", error.code.c_str(),
                     error.what());
        return 1;
    }
    return 0;
}
