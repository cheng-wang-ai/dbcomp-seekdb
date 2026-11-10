#ifndef MINIVECTORD_B_JSON_H
#define MINIVECTORD_B_JSON_H

#include <string>
#include <string_view>

namespace mvdb {

struct JsonRequest {
    bool has_id = false;
    std::string id_raw;  // exact valid JSON token, echoed unchanged
    bool has_op = false;
    std::string op;
    bool has_sql = false;
    std::string sql;
    bool has_mode = false;
    std::string search_mode;
};

bool parse_json_request(std::string_view line, JsonRequest &request,
                        std::string &error);

std::string json_quote(std::string_view text);
void append_json_string(std::string &out, std::string_view text);
void append_json_key(std::string &out, std::string_view text);

}  // namespace mvdb

#endif
