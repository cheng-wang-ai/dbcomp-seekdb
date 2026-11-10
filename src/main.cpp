#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <string>
#include <string_view>
#include <vector>

#include "db.h"
#include "json.h"
#include "util.h"

namespace {

using namespace mvdb;

void append_out_value(std::string &out, const OutValue &value) {
    switch (value.kind) {
        case OutValue::Kind::Integer:
            out += format_int(value.integer);
            break;
        case OutValue::Kind::String:
            append_json_string(out, value.text);
            break;
        case OutValue::Kind::Float:
            out += format_float(value.number);
            break;
        case OutValue::Kind::Double:
            out += format_double(value.real);
            break;
        case OutValue::Kind::Vector:
            out.push_back('[');
            for (size_t i = 0; i < value.vector.size(); ++i) {
                if (i != 0) out.push_back(',');
                out += format_float(value.vector[i]);
            }
            out.push_back(']');
            break;
    }
}

void send_line(const std::string &line) {
    if (std::fwrite(line.data(), 1, line.size(), stdout) != line.size()) {
        std::exit(1);
    }
    if (std::fflush(stdout) != 0) std::exit(1);
}

void send_error(const std::string &id_raw, const std::string &code,
                const std::string &message) {
    std::string out = "{\"id\":";
    out += id_raw.empty() ? "null" : id_raw;
    out += ",\"ok\":false,\"error\":{\"code\":";
    append_json_string(out, code.empty() ? "internal_error" : code);
    out += ",\"message\":";
    append_json_string(out, message);
    out += "}}\n";
    send_line(out);
}

void send_success(const std::string &id_raw, const ExecResult &result) {
    std::string out = "{\"id\":";
    out += id_raw.empty() ? "null" : id_raw;
    out += ",\"ok\":true";
    if (result.has_affected) {
        out += ",\"affected_rows\":";
        out += format_int(result.affected);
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
    send_line(out);
}

void print_usage(const char *program) {
    std::fprintf(stderr,
                 "usage: %s [--data-dir PATH]\n"
                 "MiniVectorDB reads JSONL requests on stdin and writes JSONL "
                 "responses on stdout. Data is stored under /data by default.\n",
                 program);
}

}  // namespace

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

    send_line("{\"type\":\"ready\"}\n");

    std::string line;
    while (std::getline(std::cin, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.size() > 64U * 1024U * 1024U) {
            send_error("null", "invalid_request", "request line is too large");
            continue;
        }
        JsonRequest request;
        std::string parse_error;
        if (!parse_json_request(line, request, parse_error)) {
            send_error("null", "invalid_request", parse_error);
            continue;
        }
        std::string id_raw = request.has_id ? request.id_raw : "null";
        try {
            if (request.op == "shutdown") {
                database.close();
                send_line("{\"id\":" + id_raw + ",\"ok\":true}\n");
                return 0;
            }
            if (request.op != "execute") {
                send_error(id_raw, "unsupported_op", "unsupported operation");
                continue;
            }
            if (!request.has_sql) {
                send_error(id_raw, "invalid_request", "missing sql field");
                continue;
            }
            std::string mode = request.has_mode ? request.search_mode : "exact";
            ExecResult result = database.execute(request.sql, mode);
            send_success(id_raw, result);
        } catch (const DbError &error) {
            send_error(id_raw, error.code, error.what());
        } catch (const std::exception &error) {
            std::fprintf(stderr, "internal error: %s\n", error.what());
            send_error(id_raw, "internal_error", error.what());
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
