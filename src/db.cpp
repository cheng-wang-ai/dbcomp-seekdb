#include "db.h"

#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <cfloat>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <exception>
#include <limits>
#include <memory>
#include <new>
#include <numeric>
#include <queue>
#include <set>
#include <string>
#include <string_view>
#include <type_traits>
#include <unordered_set>
#include <utility>
#include <vector>

#include "util.h"

#ifdef MVDB_STAGE1_TEST_COUNTERS
extern "C" {
uint64_t mvdb_stage1_candidate_rows = 0;
uint64_t mvdb_stage1_full_scan_rows = 0;
uint64_t mvdb_stage1_eq_lookups = 0;
uint64_t mvdb_stage1_eq_absent = 0;
uint64_t mvdb_stage1_wal_capacity_last = 0;
uint64_t mvdb_stage1_wal_capacity_max = 0;
uint64_t mvdb_stage1_equality_preflight_rejects = 0;
uint64_t mvdb_stage1_equality_reject_need = 0;
uint64_t mvdb_stage1_equality_reject_budget = 0;
uint64_t mvdb_stage1_equality_order_requested = 0;
uint64_t mvdb_stage1_extension_peak_rejects = 0;
uint64_t mvdb_stage1_extension_peak_need = 0;
uint64_t mvdb_stage1_extension_peak_budget = 0;
}
#endif

namespace mvdb {
namespace {

constexpr uint32_t kLogMagic = 0x314C564DU;  // "MVL1" on disk
constexpr size_t kHeaderSize = 24;
constexpr uint32_t kMaxPayload = 128U * 1024U * 1024U;
constexpr size_t kMaxTableColumns = 4096;

struct RawRecord {
    uint32_t type = 0;
    uint64_t txid = 0;
    std::string payload;
    uint64_t offset = 0;
    uint64_t next_offset = 0;
};

enum RecordType : uint32_t {
    kTableRecord = 1,
    kIndexRecord = 2,
    kRowPutRecord = 3,
    kRowDeleteRecord = 4,
    kCommitRecord = 5,
};

struct Header {
    uint32_t magic = 0;
    uint32_t type = 0;
    uint64_t txid = 0;
    uint32_t payload_length = 0;
    uint32_t crc = 0;
};

uint64_t mix_u64(uint64_t value) {
    value += 0x9E3779B97F4A7C15ULL;
    value = (value ^ (value >> 30)) * 0xBF58476D1CE4E5B9ULL;
    value = (value ^ (value >> 27)) * 0x94D049BB133111EBULL;
    return value ^ (value >> 31);
}

uint64_t hash_bytes(std::string_view text) {
    uint64_t hash = 1469598103934665603ULL;
    for (unsigned char c : text) {
        hash ^= static_cast<uint64_t>(c);
        hash *= 1099511628211ULL;
    }
    return mix_u64(hash);
}

bool next_power_of_two(size_t value, size_t &result) {
    if (value == 0) {
        result = 1;
        return true;
    }
    size_t power = 1;
    while (power < value) {
        if (power > std::numeric_limits<size_t>::max() / 2) return false;
        power *= 2;
    }
    result = power;
    return true;
}

void require(bool condition, const char *message) {
    if (!condition) fail("storage_error", message);
}

void ensure_directory(const std::string &path) {
    if (path.empty()) fail("storage_error", "empty data directory");
    std::string current;
    size_t i = 0;
    if (path[0] == '/') {
        current = "/";
        i = 1;
    }
    while (i <= path.size()) {
        size_t slash = path.find('/', i);
        std::string part = path.substr(i, slash == std::string::npos
                                              ? std::string::npos
                                              : slash - i);
        if (!part.empty()) {
            if (!current.empty() && current.back() != '/') current.push_back('/');
            current += part;
            struct stat st {};
            if (::stat(current.c_str(), &st) == 0) {
                if (!S_ISDIR(st.st_mode)) {
                    fail("storage_error",
                         "data path component is not a directory: " + current);
                }
            } else if (errno == ENOENT) {
                if (::mkdir(current.c_str(), 0755) != 0 && errno != EEXIST) {
                    fail("storage_error", errno_message("mkdir data directory"));
                }
            } else {
                fail("storage_error", errno_message("stat data directory"));
            }
        }
        if (slash == std::string::npos) break;
        i = slash + 1;
    }
}

void fsync_directory(const std::string &path) {
    int dir_fd = ::open(path.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (dir_fd < 0) {
        fail("storage_error", errno_message("open data directory"));
    }
    if (::fsync(dir_fd) != 0) {
        int saved = errno;
        ::close(dir_fd);
        errno = saved;
        fail("storage_error", errno_message("fsync data directory"));
    }
    ::close(dir_fd);
}

ssize_t pread_retry(int fd, void *buffer, size_t length, uint64_t offset) {
    ssize_t result;
    do {
        result = ::pread(fd, buffer, length, static_cast<off_t>(offset));
    } while (result < 0 && errno == EINTR);
    return result;
}

void pread_exact(int fd, void *buffer, size_t length, uint64_t offset,
                 const char *what) {
    size_t done = 0;
    while (done < length) {
        ssize_t got = pread_retry(fd, static_cast<char *>(buffer) + done,
                                  length - done, offset + done);
        if (got < 0) fail("storage_error", errno_message(what));
        if (got == 0) fail("storage_error", std::string("unexpected EOF: ") + what);
        done += static_cast<size_t>(got);
    }
}

void pwrite_all(int fd, const void *buffer, size_t length, uint64_t offset,
                const char *what) {
    size_t done = 0;
    while (done < length) {
        ssize_t wrote = ::pwrite(
            fd, static_cast<const char *>(buffer) + done, length - done,
            static_cast<off_t>(offset + done));
        if (wrote < 0) {
            if (errno == EINTR) continue;
            fail("storage_error", errno_message(what));
        }
        if (wrote == 0) fail("storage_error", std::string("short write: ") + what);
        done += static_cast<size_t>(wrote);
    }
}

void encode_header_into(const Header &header, char *out) {
    auto put32 = [&](size_t offset, uint32_t value) {
        for (int i = 0; i < 4; ++i) {
            out[offset + static_cast<size_t>(i)] =
                static_cast<char>((value >> (8 * i)) & 0xFFU);
        }
    };
    auto put64 = [&](size_t offset, uint64_t value) {
        for (int i = 0; i < 8; ++i) {
            out[offset + static_cast<size_t>(i)] =
                static_cast<char>((value >> (8 * i)) & 0xFFU);
        }
    };
    put32(0, header.magic);
    put32(4, header.type);
    put64(8, header.txid);
    put32(16, header.payload_length);
    put32(20, header.crc);
}

bool decode_header(const std::string &bytes, Header &header) {
    if (bytes.size() != kHeaderSize) return false;
    size_t pos = 0;
    header.magic = read_u32(bytes, pos);
    header.type = read_u32(bytes, pos);
    header.txid = read_u64(bytes, pos);
    header.payload_length = read_u32(bytes, pos);
    header.crc = read_u32(bytes, pos);
    return pos == bytes.size();
}

bool valid_record_type(uint32_t type) {
    return type >= kTableRecord && type <= kCommitRecord;
}

enum class ReadStatus { Ok, Eof, Invalid };

ReadStatus read_record_from(int fd, uint64_t file_size, uint64_t offset,
                            RawRecord &record) {
    if (offset == file_size) return ReadStatus::Eof;
    if (offset > file_size) return ReadStatus::Invalid;
    if (file_size - offset < kHeaderSize) return ReadStatus::Invalid;
    std::string header_bytes(kHeaderSize, '\0');
    ssize_t got = pread_retry(fd, &header_bytes[0], kHeaderSize, offset);
    if (got != static_cast<ssize_t>(kHeaderSize)) return ReadStatus::Invalid;
    Header header;
    if (!decode_header(header_bytes, header)) return ReadStatus::Invalid;
    if (header.magic != kLogMagic || !valid_record_type(header.type)) {
        return ReadStatus::Invalid;
    }
    if (header.payload_length > kMaxPayload) return ReadStatus::Invalid;
    uint64_t end = offset + kHeaderSize + header.payload_length;
    if (end > file_size || end < offset) return ReadStatus::Invalid;
    std::string payload(header.payload_length, '\0');
    if (header.payload_length > 0) {
        ssize_t payload_got =
            pread_retry(fd, &payload[0], header.payload_length,
                        offset + kHeaderSize);
        if (payload_got != static_cast<ssize_t>(header.payload_length)) {
            return ReadStatus::Invalid;
        }
    }
    if (crc32(payload.data(), payload.size()) != header.crc) {
        return ReadStatus::Invalid;
    }
    record.type = header.type;
    record.txid = header.txid;
    record.payload = std::move(payload);
    record.offset = offset;
    record.next_offset = end;
    return ReadStatus::Ok;
}

void append_float_bits(std::string &out, float value) {
    uint32_t bits = 0;
    std::memcpy(&bits, &value, sizeof(bits));
    append_u32(out, bits);
}

float read_float_bits(const std::string &in, size_t &pos) {
    uint32_t bits = read_u32(in, pos);
    float value = 0.0f;
    std::memcpy(&value, &bits, sizeof(value));
    return value;
}

void append_string16(std::string &out, const std::string &text) {
    if (text.size() > std::numeric_limits<uint16_t>::max()) {
        fail("storage_error", "name too long for storage");
    }
    append_u16(out, static_cast<uint16_t>(text.size()));
    out += text;
}

std::string read_string16(const std::string &in, size_t &pos) {
    uint16_t length = read_u16(in, pos);
    return read_bytes(in, pos, length);
}

std::string join_vector_text(const std::string &column,
                             const std::string &literal) {
    std::string result = "L2_DISTANCE(";
    result += column;
    result += ", '";
    result += literal;
    result += "')";
    return result;
}

}  // namespace

Database::Database(std::string data_dir) : data_dir_(std::move(data_dir)) {}

Database::~Database() {
    try {
        close();
    } catch (...) {
    }
}

void Database::open() {
    if (fd_ >= 0) return;
    ensure_directory(data_dir_);
    log_path_ = data_dir_;
    if (!log_path_.empty() && log_path_.back() != '/') log_path_.push_back('/');
    log_path_ += "minivectordb.log";
    fd_ = ::open(log_path_.c_str(), O_RDWR | O_CREAT | O_CLOEXEC, 0644);
    if (fd_ < 0) fail("storage_error", errno_message("open database log"));
    if (::flock(fd_, LOCK_EX | LOCK_NB) != 0) {
        int saved = errno;
        ::close(fd_);
        fd_ = -1;
        errno = saved;
        fail("storage_error", errno_message("lock database log"));
    }
    struct stat st {};
    if (::fstat(fd_, &st) != 0) {
        fail("storage_error", errno_message("stat database log"));
    }
    end_offset_ = static_cast<uint64_t>(st.st_size);
    fsync_directory(data_dir_);
    recover();
}

void Database::close() {
    compact_invalidate();
    row_cache_clear();
    if (tx_active_) {
        tx_changes_.clear();
        tx_active_ = false;
    }
    if (fd_ >= 0 && poisoned_) {
        ::close(fd_);
        fd_ = -1;
        return;
    }
    if (fd_ >= 0) {
        if (::fsync(fd_) != 0) {
            int saved = errno;
            ::close(fd_);
            fd_ = -1;
            errno = saved;
            fail("storage_error", errno_message("fsync database log on close"));
        }
        if (::close(fd_) != 0) {
            fd_ = -1;
            fail("storage_error", errno_message("close database log"));
        }
        fd_ = -1;
    }
}

void Database::recover() {
    compact_invalidate();
    row_cache_clear();
    struct stat st {};
    if (::fstat(fd_, &st) != 0) {
        fail("storage_error", errno_message("stat database log during recovery"));
    }
    uint64_t file_size = static_cast<uint64_t>(st.st_size);
    uint64_t last_commit_end = 0;
    uint64_t offset = 0;
    std::unordered_set<uint64_t> committed;
    while (offset < file_size) {
        RawRecord record;
        ReadStatus status = read_record_from(fd_, file_size, offset, record);
        if (status != ReadStatus::Ok) break;
        if (record.type == kCommitRecord) {
            committed.insert(record.txid);
            last_commit_end = record.next_offset;
        }
        offset = record.next_offset;
    }
    if (file_size > last_commit_end) {
        // A torn write or a transaction without a durable commit marker is
        // never made visible.  Truncating is idempotent, so a second crash
        // during recovery leaves the already-committed prefix untouched.
        if (::ftruncate(fd_, static_cast<off_t>(last_commit_end)) != 0) {
            fail("storage_error", errno_message("truncate torn log tail"));
        }
        if (::fsync(fd_) != 0) {
            fail("storage_error", errno_message("fsync truncated log tail"));
        }
        fsync_directory(data_dir_);
        file_size = last_commit_end;
    }
    end_offset_ = file_size;
    next_txid_ = 1;
    next_table_id_ = 1;
    tables_.clear();
    table_by_name_.clear();
    load_metadata_and_rows(last_commit_end, committed);
    rebuild_refs();
    for (const Table &table : tables_) ensure_index_ready(table);
}

void Database::load_metadata_and_rows(
    uint64_t valid_end, const std::unordered_set<uint64_t> &committed) {
    uint64_t offset = 0;
    while (offset < valid_end) {
        RawRecord record;
        ReadStatus status = read_record_from(fd_, valid_end, offset, record);
        if (status != ReadStatus::Ok) {
            fail("storage_error", "invalid record inside committed log prefix");
        }
        offset = record.next_offset;
        if (committed.find(record.txid) == committed.end()) continue;
        if (record.txid >= next_txid_) {
            next_txid_ = record.txid == std::numeric_limits<uint64_t>::max()
                             ? record.txid
                             : record.txid + 1;
        }
        if (record.type == kTableRecord) {
            Table table = decode_table(record.payload);
            add_table(std::move(table));
        } else if (record.type == kIndexRecord) {
            uint32_t table_id = 0;
            IndexDef index = decode_index(record.payload, &table_id);
            Table &table = table_by_id(table_id);
            bool duplicate = false;
            for (const IndexDef &existing : table.indexes) {
                if (lower_ascii(existing.name) == lower_ascii(index.name)) {
                    duplicate = true;
                    break;
                }
            }
            if (!duplicate) table.indexes.push_back(std::move(index));
        } else if (record.type == kRowPutRecord) {
            size_t pos = 0;
            require(record.payload.size() >= 12, "short row record");
            uint32_t table_id = read_u32(record.payload, pos);
            int64_t key = read_i64(record.payload, pos);
            Table &table = table_by_id(table_id);
            (void)key;
            table.live[key] = record.offset;
        } else if (record.type == kRowDeleteRecord) {
            size_t pos = 0;
            require(record.payload.size() >= 12, "short delete record");
            uint32_t table_id = read_u32(record.payload, pos);
            int64_t key = read_i64(record.payload, pos);
            Table &table = table_by_id(table_id);
            table.live.erase(key);
        }
    }
    for (const Table &table : tables_) {
        for (const IndexDef &index : table.indexes) {
            if (index.column >= table.columns.size() ||
                table.columns[index.column].type != ColumnType::Vector) {
                fail("storage_error", "persisted vector index is invalid");
            }
        }
    }
}

void Database::rebuild_refs() {
    for (Table &table : tables_) {
        table.refs.clear();
        table.refs.reserve(table.live.size());
        for (const auto &entry : table.live) {
            table.refs.emplace_back(entry.first, entry.second);
        }
        std::sort(table.refs.begin(), table.refs.end(),
                  [](const auto &a, const auto &b) {
                      if (a.second != b.second) return a.second < b.second;
                      return a.first < b.first;
                  });
    }
}

Database::Table *Database::find_table(const std::string &name) {
    auto it = table_by_name_.find(lower_ascii(name));
    if (it == table_by_name_.end()) return nullptr;
    return &tables_[it->second];
}

const Database::Table *Database::find_table(const std::string &name) const {
    auto it = table_by_name_.find(lower_ascii(name));
    if (it == table_by_name_.end()) return nullptr;
    return &tables_[it->second];
}

Database::Table &Database::table_by_id(uint32_t id) {
    for (Table &table : tables_) {
        if (table.id == id) return table;
    }
    fail("storage_error", "record references an unknown table id");
}

uint32_t Database::resolve_column(const Table &table,
                                  const std::string &name) const {
    auto it = table.column_by_name.find(lower_ascii(name));
    if (it == table.column_by_name.end()) {
        fail("column_not_found", "unknown column: " + name);
    }
    return it->second;
}

std::string Database::encode_table(const Table &table) const {
    std::string payload;
    append_u32(payload, table.id);
    append_string16(payload, table.name);
    if (table.columns.size() > kMaxTableColumns) {
        fail("storage_error", "too many columns");
    }
    append_u16(payload, static_cast<uint16_t>(table.columns.size()));
    for (const ColumnDef &column : table.columns) {
        append_u8(payload, static_cast<uint8_t>(column.type));
        append_string16(payload, column.name);
        append_u32(payload, column.parameter);
        append_u8(payload, column.primary ? 1 : 0);
    }
    if (payload.size() > kMaxPayload) {
        fail("storage_error", "table definition too large");
    }
    return payload;
}

Database::Table Database::decode_table(const std::string &payload) const {
    size_t pos = 0;
    Table table;
    table.id = read_u32(payload, pos);
    require(table.id != 0, "table id zero in log");
    table.name = read_string16(payload, pos);
    require(!table.name.empty(), "empty table name in log");
    uint16_t count = read_u16(payload, pos);
    require(count > 0 && static_cast<size_t>(count) <= kMaxTableColumns,
            "invalid column count in log");
    table.columns.reserve(count);
    int pk_count = 0;
    int vector_count = 0;
    for (uint16_t i = 0; i < count; ++i) {
        ColumnDef column;
        column.type = static_cast<ColumnType>(read_u8(payload, pos));
        require(column.type == ColumnType::BigInt ||
                    column.type == ColumnType::Varchar ||
                    column.type == ColumnType::Vector,
                "invalid column type in log");
        column.name = read_string16(payload, pos);
        require(!column.name.empty(), "empty column name in log");
        column.parameter = read_u32(payload, pos);
        column.primary = read_u8(payload, pos) != 0;
        if (column.type == ColumnType::Varchar) {
            require(column.parameter > 0, "invalid VARCHAR length in log");
        } else if (column.type == ColumnType::Vector) {
            require(column.parameter > 0 && column.parameter <= 65536,
                    "invalid VECTOR dimension in log");
            ++vector_count;
        }
        if (column.primary) {
            ++pk_count;
            table.pk_index = i;
            require(column.type == ColumnType::BigInt,
                    "primary key is not BIGINT in log");
        }
        if (column.type == ColumnType::Vector && vector_count == 1) {
            table.vector_index = static_cast<int>(i);
        }
        std::string normalized = lower_ascii(column.name);
        require(table.column_by_name.find(normalized) == table.column_by_name.end(),
                "duplicate column name in log");
        table.column_by_name[normalized] = i;
        table.columns.push_back(std::move(column));
    }
    require(pos == payload.size(), "trailing bytes in table definition");
    require(pk_count == 1, "table in log has no single primary key");
    require(vector_count <= 1, "table in log has multiple vector columns");
    return table;
}

std::string Database::encode_index(uint32_t table_id,
                                   const IndexDef &index) const {
    std::string payload;
    append_u32(payload, table_id);
    append_string16(payload, index.name);
    append_u32(payload, index.column);
    return payload;
}

Database::IndexDef Database::decode_index(const std::string &payload,
                                          uint32_t *table_id) const {
    size_t pos = 0;
    *table_id = read_u32(payload, pos);
    IndexDef index;
    index.name = read_string16(payload, pos);
    index.column = read_u32(payload, pos);
    require(!index.name.empty(), "empty index name in log");
    require(pos == payload.size(), "trailing bytes in index definition");
    return index;
}

std::string Database::encode_put(const Table &table, const Row &row) const {
    require(row.values.size() == table.columns.size(), "row/table shape mismatch");
    std::string payload;
    payload.reserve(12 + table.columns.size() * 8);
    append_u32(payload, table.id);
    append_i64(payload, row.pk);
    for (size_t i = 0; i < table.columns.size(); ++i) {
        if (static_cast<uint32_t>(i) == table.pk_index) continue;
        const ColumnDef &column = table.columns[i];
        const Value &value = row.values[i];
        if (column.type == ColumnType::BigInt) {
            append_i64(payload, value.integer);
        } else if (column.type == ColumnType::Varchar) {
            append_u32(payload, static_cast<uint32_t>(value.text.size()));
            payload += value.text;
        } else if (column.type == ColumnType::Vector) {
            require(value.vector.size() == column.parameter,
                    "vector dimension mismatch while encoding");
            for (float number : value.vector) append_float_bits(payload, number);
        }
    }
    if (payload.size() > kMaxPayload) {
        fail("storage_error", "row record too large");
    }
    return payload;
}

size_t Database::encoded_put_payload_size(const Table &table,
                                              const Row &row) const {
    require(row.values.size() == table.columns.size(),
            "row/table shape mismatch");
    // 4-byte table id plus 8-byte signed primary key.
    size_t total = 12;
    auto add = [&](size_t amount) {
        if (amount > kMaxPayload - total) {
            fail("storage_error", "row record too large");
        }
        total += amount;
    };
    for (size_t i = 0; i < table.columns.size(); ++i) {
        if (static_cast<uint32_t>(i) == table.pk_index) continue;
        const ColumnDef &column = table.columns[i];
        const Value &value = row.values[i];
        if (column.type == ColumnType::BigInt) {
            add(8);
        } else if (column.type == ColumnType::Varchar) {
            if (value.text.size() > std::numeric_limits<uint32_t>::max()) {
                fail("storage_error", "varchar value too large for storage");
            }
            add(4);
            add(value.text.size());
        } else if (column.type == ColumnType::Vector) {
            require(value.vector.size() == column.parameter,
                    "vector dimension mismatch while sizing");
            const size_t bytes = static_cast<size_t>(column.parameter) *
                                 sizeof(float);
            add(bytes);
        } else {
            fail("storage_error", "invalid column type while sizing");
        }
    }
    return total;
}

std::string Database::encode_delete(uint32_t table_id, int64_t key) const {
    std::string payload;
    append_u32(payload, table_id);
    append_i64(payload, key);
    return payload;
}

Row Database::read_row_uncached(const Table &table, uint64_t offset) const {
    std::string header_bytes(kHeaderSize, '\0');
    pread_exact(fd_, &header_bytes[0], kHeaderSize, offset, "read row header");
    Header header;
    require(decode_header(header_bytes, header), "invalid row header");
    require(header.magic == kLogMagic, "invalid row header magic");
    require(header.type == kRowPutRecord, "row offset points to wrong record type");
    require(header.payload_length <= kMaxPayload, "row record too large");
    std::string payload(header.payload_length, '\0');
    if (header.payload_length > 0) {
        pread_exact(fd_, &payload[0], header.payload_length, offset + kHeaderSize,
                    "read row payload");
    }
    if (crc32(payload.data(), payload.size()) != header.crc) {
        fail("storage_error", "row checksum mismatch");
    }
    size_t pos = 0;
    uint32_t table_id = read_u32(payload, pos);
    require(table_id == table.id, "row belongs to another table");
    int64_t key = read_i64(payload, pos);
    Row row;
    row.values.resize(table.columns.size());
    row.pk = key;
    for (size_t i = 0; i < table.columns.size(); ++i) {
        const ColumnDef &column = table.columns[i];
        Value &value = row.values[i];
        value.type = column.type;
        if (static_cast<uint32_t>(i) == table.pk_index) {
            value.integer = key;
        } else if (column.type == ColumnType::BigInt) {
            value.integer = read_i64(payload, pos);
        } else if (column.type == ColumnType::Varchar) {
            uint32_t length = read_u32(payload, pos);
            value.text = read_bytes(payload, pos, length);
        } else if (column.type == ColumnType::Vector) {
            value.vector.resize(column.parameter);
            for (uint32_t d = 0; d < column.parameter; ++d) {
                value.vector[d] = read_float_bits(payload, pos);
            }
        }
    }
    require(pos == payload.size(), "trailing bytes in row record");
    return row;
}

size_t Database::row_cache_dynamic_limit() const {
    return (compact_cache_.valid || compact_building_)
               ? kRowCacheCompactLimitBytes
               : kRowCacheLimitBytes;
}

void Database::row_cache_trim_to(size_t limit) const {
    while (row_cache_bytes_ > limit && !row_cache_lru_.empty()) {
        row_cache_erase(row_cache_lru_.back());
    }
}

size_t Database::row_cache_cost(const Row &row) {
    // Conservative accounting: the entry object itself, fixed map/list and
    // allocator overhead, then all dynamic capacities held by the row.
    size_t cost = sizeof(RowCacheEntry) + 256;
    if (row.values.capacity() != 0) cost += 32;
    cost += row.values.capacity() * sizeof(Value);
    for (const Value &value : row.values) {
        cost += value.text.capacity();
        cost += value.vector.capacity() * sizeof(float);
        if (!value.text.empty()) cost += 32;
        if (!value.vector.empty()) cost += 32;
    }
    return cost;
}

void Database::row_cache_erase(uint64_t offset) const {
    auto it = row_cache_.find(offset);
    if (it == row_cache_.end()) return;
    if (row_cache_bytes_ < it->second.cost) {
        // Should not happen; clear both containers rather than continuing
        // with a cache-size accounting invariant that is known to be broken.
        row_cache_clear();
        return;
    }
    row_cache_bytes_ -= it->second.cost;
    row_cache_lru_.erase(it->second.lru_position);
    row_cache_.erase(it);
}

void Database::row_cache_clear() const {
    row_cache_.clear();
    row_cache_lru_.clear();
    row_cache_bytes_ = 0;
}

void Database::compact_clear_data() {
    static_assert(std::is_nothrow_move_assignable<CompactCache>::value,
                  "compact cache clear must not throw");
    compact_cache_ = CompactCache();
    compact_building_ = false;
}

void Database::compact_invalidate() {
    compact_clear_data();
    compact_negative_valid_ = false;
    compact_negative_scalar_count_ = 0;
}

void Database::compact_record_negative(
    uint32_t table_id, uint32_t vector_column,
    const std::vector<uint32_t> &scalars) noexcept {
    compact_negative_valid_ = false;
    compact_negative_scalar_count_ = 0;
    if (scalars.size() > kCompactNegativeShapeMax) return;
    for (size_t i = 0; i < scalars.size(); ++i) {
        compact_negative_scalars_[i] = scalars[i];
    }
    compact_negative_scalar_count_ = scalars.size();
    compact_negative_table_ = table_id;
    compact_negative_column_ = vector_column;
    compact_negative_valid_ = true;
}

bool Database::compact_negative_matches(
    uint32_t table_id, uint32_t vector_column,
    const std::vector<uint32_t> &scalars) const noexcept {
    if (!compact_negative_valid_ ||
        compact_negative_table_ != table_id ||
        compact_negative_column_ != vector_column ||
        compact_negative_scalar_count_ != scalars.size()) {
        return false;
    }
    for (size_t i = 0; i < scalars.size(); ++i) {
        if (compact_negative_scalars_[i] != scalars[i]) return false;
    }
    return true;
}

void Database::row_cache_insert(uint64_t offset, uint32_t table_id,
                                const Row &row) const {
    const size_t cost = row_cache_cost(row);
    const size_t limit = row_cache_dynamic_limit();
    if (cost > kRowCacheMaxEntryBytes || cost > limit) return;
    auto existing = row_cache_.find(offset);
    if (existing != row_cache_.end()) {
        if (existing->second.table_id == table_id) {
            row_cache_lru_.splice(row_cache_lru_.begin(), row_cache_lru_,
                                  existing->second.lru_position);
            return;
        }
        row_cache_erase(offset);
    }
    // Evict before insertion so the live cache never temporarily exceeds the
    // stated bound.  The new offset is not in the LRU list yet.
    while (!row_cache_lru_.empty() &&
           row_cache_bytes_ + cost > limit) {
        row_cache_erase(row_cache_lru_.back());
    }
    if (row_cache_bytes_ + cost > limit) {
        row_cache_clear();
        return;
    }
    RowCacheEntry entry;
    entry.table_id = table_id;
    entry.cost = cost;
    entry.row = row;  // may throw; caller treats cache insertion as best-effort
    row_cache_lru_.push_front(offset);
    entry.lru_position = row_cache_lru_.begin();
    auto inserted = row_cache_.emplace(offset, std::move(entry));
    if (!inserted.second) {
        // Defensive: do not leave an LRU entry without a matching map entry.
        row_cache_clear();
        return;
    }
    row_cache_bytes_ += inserted.first->second.cost;
    while (row_cache_bytes_ > limit && !row_cache_lru_.empty()) {
        row_cache_erase(row_cache_lru_.back());
    }
    if (row_cache_bytes_ > limit) row_cache_clear();
}

Row Database::read_row(const Table &table, uint64_t offset) const {
    auto cached = row_cache_.find(offset);
    if (cached != row_cache_.end() && cached->second.table_id == table.id) {
        row_cache_lru_.splice(row_cache_lru_.begin(), row_cache_lru_,
                              cached->second.lru_position);
        return cached->second.row;
    }
    if (cached != row_cache_.end()) {
        // Defensive: a log offset belongs to one table.  Never let a stale or
        // mismatched entry answer a read.
        row_cache_erase(offset);
    }
    Row row = read_row_uncached(table, offset);
    try {
        row_cache_insert(offset, table.id, row);
    } catch (const std::exception &) {
        // A cache failure must not turn a valid row read into a query failure.
        row_cache_clear();
    }
    return row;
}

bool Database::load_visible_row(const Table &table, int64_t key,
                                Row &row) const {
    if (tx_active_) {
        auto table_it = tx_changes_.find(table.id);
        if (table_it != tx_changes_.end()) {
            auto change_it = table_it->second.find(key);
            if (change_it != table_it->second.end()) {
                if (change_it->second.deleted) return false;
                row = change_it->second.row;
                return true;
            }
        }
    }
    auto live_it = table.live.find(key);
    if (live_it == table.live.end()) return false;
    row = read_row(table, live_it->second);
    return true;
}

bool Database::visible_exists(const Table &table, int64_t key) const {
    if (tx_active_) {
        auto table_it = tx_changes_.find(table.id);
        if (table_it != tx_changes_.end()) {
            auto change_it = table_it->second.find(key);
            if (change_it != table_it->second.end()) {
                return !change_it->second.deleted;
            }
        }
    }
    return table.live.find(key) != table.live.end();
}

void Database::wal_begin(size_t capacity) {
    if (fd_ < 0 || poisoned_) {
        fail("storage_error", "database is not writable");
    }
    if (wal_active_) {
        fail("storage_error", "nested log transaction");
    }
    if (next_txid_ == std::numeric_limits<uint64_t>::max()) {
        fail("storage_error", "transaction id space exhausted");
    }
    if (capacity == 0) capacity = kHeaderSize + 4;
    capacity = std::min(capacity, kWalBatchLimitBytes);
    // Allocate the exact fixed capacity before publishing wal_active_.  A
    // failure here leaves the WAL inactive and retryable; no bytes have been
    // written.  std::unique_ptr<char[]> does not zero-initialize the array.
    std::unique_ptr<char[]> buffer(new char[capacity]);
    wal_buffer_ = std::move(buffer);
    wal_buffer_capacity_ = capacity;
    wal_buffer_size_ = 0;
    wal_active_ = true;
    wal_txid_ = next_txid_;
    wal_start_offset_ = end_offset_;
    wal_cursor_ = end_offset_;
    wal_buffer_offset_ = end_offset_;
    wal_item_count_ = 0;
#ifdef MVDB_STAGE1_TEST_COUNTERS
    mvdb_stage1_wal_capacity_last = capacity;
    if (capacity > mvdb_stage1_wal_capacity_max) {
        mvdb_stage1_wal_capacity_max = capacity;
    }
#endif
}

void Database::wal_flush() {
    if (wal_buffer_size_ == 0) return;
    pwrite_all(fd_, wal_buffer_.get(), wal_buffer_size_, wal_buffer_offset_,
               "append log batch");
    wal_buffer_size_ = 0;
    wal_buffer_offset_ = wal_cursor_;
}

uint64_t Database::wal_append_record_impl(uint32_t type,
                                          const std::string &payload,
                                          bool count_item) {
    if (!wal_active_ || fd_ < 0 || poisoned_) {
        fail("storage_error", "log transaction is not active");
    }
    if (!valid_record_type(type)) {
        fail("storage_error", "invalid log record type");
    }
    if (payload.size() > kMaxPayload) {
        fail("storage_error", "log record payload is too large");
    }
    if (count_item &&
        wal_item_count_ >= std::numeric_limits<uint32_t>::max()) {
        fail("storage_error", "transaction record count exhausted");
    }
    const uint64_t record_size =
        static_cast<uint64_t>(kHeaderSize) + payload.size();
    const uint64_t max_offset =
        static_cast<uint64_t>(std::numeric_limits<off_t>::max());
    if (record_size > max_offset ||
        wal_cursor_ > max_offset - record_size) {
        fail("storage_error", "transaction log offset overflow");
    }
    Header header;
    header.magic = kLogMagic;
    header.type = type;
    header.txid = wal_txid_;
    header.payload_length = static_cast<uint32_t>(payload.size());
    header.crc = crc32(payload.data(), payload.size());
    const uint64_t offset = wal_cursor_;
    if (record_size > wal_buffer_capacity_) {
        // A record larger than the fixed batch allocation is streamed
        // directly.  The allocation itself never grows.
        wal_flush();
        char header_bytes[kHeaderSize];
        encode_header_into(header, header_bytes);
        pwrite_all(fd_, header_bytes, kHeaderSize, wal_cursor_,
                   "append log record header");
        if (!payload.empty()) {
            pwrite_all(fd_, payload.data(), payload.size(),
                       wal_cursor_ + kHeaderSize, "append log record payload");
        }
        wal_cursor_ += record_size;
        wal_buffer_offset_ = wal_cursor_;
    } else {
        const size_t size = static_cast<size_t>(record_size);
        if (wal_buffer_size_ > wal_buffer_capacity_ - size) {
            wal_flush();
        }
        if (wal_buffer_size_ == 0) wal_buffer_offset_ = wal_cursor_;
        char header_bytes[kHeaderSize];
        encode_header_into(header, header_bytes);
        std::memcpy(wal_buffer_.get() + wal_buffer_size_, header_bytes,
                    kHeaderSize);
        wal_buffer_size_ += kHeaderSize;
        if (!payload.empty()) {
            std::memcpy(wal_buffer_.get() + wal_buffer_size_, payload.data(),
                        payload.size());
            wal_buffer_size_ += payload.size();
        }
        wal_cursor_ += record_size;
    }
    if (count_item) ++wal_item_count_;
    return offset;
}

uint64_t Database::wal_append_record(uint32_t type,
                                     const std::string &payload) {
    return wal_append_record_impl(type, payload, true);
}

void Database::wal_append_commit() {
    if (!wal_active_) fail("storage_error", "log transaction is not active");
    std::string commit_payload;
    append_u32(commit_payload, static_cast<uint32_t>(wal_item_count_));
    wal_append_record_impl(kCommitRecord, commit_payload, false);
}

void Database::wal_finish() {
    if (!wal_active_) fail("storage_error", "log transaction is not active");
    wal_flush();
    if (fd_ < 0 || ::fdatasync(fd_) != 0) {
        fail("storage_error", errno_message("fdatasync committed transaction"));
    }
    // Publish the new tail and transaction id only after the commit marker is
    // durable.  A failed fdatasync leaves both at their pre-transaction values
    // and the caller truncates the uncommitted tail.
    end_offset_ = wal_cursor_;
    next_txid_ = wal_txid_ + 1;
    wal_active_ = false;
    wal_buffer_.reset();
    wal_buffer_capacity_ = 0;
    wal_buffer_size_ = 0;
}

bool Database::wal_abort() noexcept {
    if (!wal_active_) return true;
    wal_active_ = false;
    bool cleaned = false;
    if (fd_ >= 0) {
        if (::ftruncate(fd_, static_cast<off_t>(wal_start_offset_)) == 0 &&
            ::fsync(fd_) == 0) {
            cleaned = true;
        }
    }
    if (!cleaned) {
        // The tail cannot be proven removed.  Stop using this handle rather
        // than allow a later transaction to reuse the txid while orphaned
        // records remain in the log.
        poisoned_ = true;
        if (fd_ >= 0) {
            ::close(fd_);
            fd_ = -1;
        }
    }
    wal_cursor_ = wal_start_offset_;
    wal_buffer_.reset();
    wal_buffer_capacity_ = 0;
    wal_buffer_size_ = 0;
    compact_invalidate();
    row_cache_clear();
    return cleaned;
}

void Database::fail_stop_after_durable() noexcept {
    poisoned_ = true;
    wal_active_ = false;
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
    compact_invalidate();
    row_cache_clear();
}

void Database::apply_staged_put(Table &table, int64_t key, uint64_t offset) {
    // The caller reserved the live-map node and refs capacity before writing
    // the durable transaction.  A failure here is post-commit corruption, so
    // callers turn any exception into a poisoned/closed handle.
    auto live = table.live.find(key);
    if (live == table.live.end()) {
        fail("storage_error", "staged primary key is missing");
    }
    live->second = offset;
    table.refs.emplace_back(key, offset);
}

uint64_t Database::append_transaction(std::vector<LogItem> &items) {
    if (fd_ < 0 || poisoned_) {
        fail("storage_error", "database is not writable");
    }
    if (items.size() > std::numeric_limits<uint32_t>::max()) {
        fail("storage_error", "transaction record count exhausted");
    }
    size_t capacity = kHeaderSize + 4;  // commit marker
    bool large = false;
    for (const LogItem &item : items) {
        if (item.payload.size() > kMaxPayload) {
            fail("storage_error", "log record payload is too large");
        }
        const size_t record = kHeaderSize + item.payload.size();
        if (record > kWalBatchLimitBytes) {
            large = true;
        } else if (!large) {
            if (record > kWalBatchLimitBytes - capacity) {
                large = true;
            } else {
                capacity += record;
            }
        }
    }
    compact_invalidate();
    wal_begin(large ? kWalBatchLimitBytes : capacity);
    const uint64_t txid = wal_txid_;
    try {
        for (LogItem &item : items) {
            item.offset = wal_append_record(item.type, item.payload);
        }
        wal_append_commit();
        wal_finish();
    } catch (...) {
        wal_abort();
        throw;
    }
    return txid;
}

void Database::truncate_tail(uint64_t offset) {
    compact_invalidate();
    row_cache_clear();
    if (::ftruncate(fd_, static_cast<off_t>(offset)) != 0) {
        fail("storage_error", errno_message("truncate log tail"));
    }
    if (::fsync(fd_) != 0) {
        fail("storage_error", errno_message("fsync truncated log"));
    }
    end_offset_ = offset;
}

void Database::add_table(Table table) {
    if (table.name.empty()) fail("storage_error", "empty table name");
    if (find_table(table.name) != nullptr) {
        fail("table_exists", "table already exists: " + table.name);
    }
    if (table.id >= next_table_id_) {
        next_table_id_ = table.id == std::numeric_limits<uint32_t>::max()
                             ? table.id
                             : table.id + 1;
    }
    size_t index = tables_.size();
    table_by_name_[lower_ascii(table.name)] = index;
    tables_.push_back(std::move(table));
}

void Database::commit_table(const Table &table) {
    std::vector<LogItem> items;
    LogItem item;
    item.type = kTableRecord;
    item.payload = encode_table(table);
    items.push_back(std::move(item));
    append_transaction(items);
    try {
        add_table(table);
    } catch (...) {
        fail_stop_after_durable();
        fail("storage_error",
             "in-memory table apply failed after durable commit");
    }
    if (table.id >= next_table_id_) {
        next_table_id_ = table.id + 1;
    }
}

void Database::commit_index(const Table &table, const IndexDef &index,
                            size_t table_index) {
    std::vector<LogItem> items;
    LogItem item;
    item.type = kIndexRecord;
    item.payload = encode_index(table.id, index);
    items.push_back(std::move(item));
    append_transaction(items);
    try {
        Table &stored = tables_[table_index];
        stored.indexes.push_back(index);
    } catch (...) {
        fail_stop_after_durable();
        fail("storage_error",
             "in-memory index apply failed after durable commit");
    }
}

void Database::apply_row_put(Table &table, int64_t key, uint64_t offset) {
    compact_invalidate();
    auto existing = table.live.find(key);
    if (existing != table.live.end()) row_cache_erase(existing->second);
    table.live[key] = offset;
    table.refs.emplace_back(key, offset);
}

void Database::apply_row_delete(Table &table, int64_t key) {
    compact_invalidate();
    auto existing = table.live.find(key);
    if (existing != table.live.end()) row_cache_erase(existing->second);
    table.live.erase(key);
}

void Database::compact_refs(Table &table) {
    const size_t limit = table.live.size() > (std::numeric_limits<size_t>::max() - 1024) / 2
                             ? std::numeric_limits<size_t>::max()
                             : table.live.size() * 2 + 1024;
    if (table.refs.size() <= limit) return;
    std::vector<std::pair<int64_t, uint64_t>> rebuilt;
    rebuilt.reserve(table.live.size());
    for (const auto &entry : table.live) {
        rebuilt.emplace_back(entry.first, entry.second);
    }
    std::sort(rebuilt.begin(), rebuilt.end(),
              [](const auto &a, const auto &b) {
                  if (a.second != b.second) return a.second < b.second;
                  return a.first < b.first;
              });
    table.refs.swap(rebuilt);
}

void Database::commit_row_changes(Table &table,
                                  const std::map<int64_t, Change> &changes,
                                  size_t table_index) {
    (void)table_index;
    if (changes.empty()) return;
    size_t put_count = 0;
    size_t capacity = kHeaderSize + 4;  // commit marker
    bool large = false;
    for (const auto &entry : changes) {
        if (!entry.second.deleted) ++put_count;
        const size_t payload = entry.second.deleted
                                   ? 12
                                   : encoded_put_payload_size(table,
                                                              entry.second.row);
        const size_t record = kHeaderSize + payload;
        if (record > kWalBatchLimitBytes) {
            large = true;
        } else if (!large) {
            if (record > kWalBatchLimitBytes - capacity) {
                large = true;
            } else {
                capacity += record;
            }
        }
    }
    // Invalidate any compact view before staging live-map nodes.  The staged
    // nodes are internal until the commit marker is durable; on a failed
    // append (and successful cleanup) they are removed again.
    compact_invalidate();
    std::vector<int64_t> staged;
    staged.reserve(put_count);
    std::vector<uint64_t> offsets;
    offsets.reserve(changes.size());
    table.live.reserve(table.live.size() + put_count);
    table.refs.reserve(table.refs.size() + put_count);
    try {
        for (const auto &entry : changes) {
            if (entry.second.deleted) continue;
            if (table.live.find(entry.first) == table.live.end()) {
                table.live.emplace(entry.first, 0);
                staged.push_back(entry.first);
            }
        }
    } catch (...) {
        for (int64_t key : staged) table.live.erase(key);
        throw;
    }
    try {
        wal_begin(large ? kWalBatchLimitBytes : capacity);
        for (const auto &entry : changes) {
            std::string payload;
            uint32_t type = 0;
            if (entry.second.deleted) {
                type = kRowDeleteRecord;
                payload = encode_delete(table.id, entry.first);
            } else {
                type = kRowPutRecord;
                payload = encode_put(table, entry.second.row);
            }
            offsets.push_back(wal_append_record(type, payload));
        }
        wal_append_commit();
        wal_finish();
    } catch (...) {
        const bool cleaned = wal_abort();
        if (cleaned) {
            for (int64_t key : staged) table.live.erase(key);
        }
        throw;
    }
    try {
        size_t index = 0;
        for (const auto &entry : changes) {
            if (entry.second.deleted) {
                apply_row_delete(table, entry.first);
            } else {
                apply_staged_put(table, entry.first, offsets[index]);
            }
            ++index;
        }
        compact_refs(table);
    } catch (...) {
        fail_stop_after_durable();
        fail("storage_error",
             "in-memory apply failed after durable commit");
    }
}

void Database::install_overlay_changes(
    uint32_t table_id, std::map<int64_t, Change> &changes) {
    if (changes.empty()) return;
    static_assert(std::is_nothrow_move_assignable<Change>::value,
                  "transaction overlay replacement must not throw");
    static_assert(std::is_nothrow_move_constructible<Change>::value,
                  "transaction overlay node transfer must not throw");
    // The caller builds the complete statement-local map first.  Creating the
    // outer per-table map is the only allocation before installation; every
    // subsequent replacement is a no-throw move and every new key transfers a
    // pre-built node without another allocation.
    auto table_it = tx_changes_.find(table_id);
    if (table_it == tx_changes_.end()) {
        table_it = tx_changes_.try_emplace(table_id).first;
    }
    auto &overlay = table_it->second;
    while (!changes.empty()) {
        auto it = changes.begin();
        auto existing = overlay.find(it->first);
        if (existing != overlay.end()) {
            existing->second = std::move(it->second);
            changes.erase(it);
        } else {
            auto inserted = overlay.insert(changes.extract(it));
            if (!inserted.inserted) {
                // Impossible in this single-threaded executor after the
                // find() above; retain a hard invariant check rather than
                // silently dropping a row.
                fail("storage_error", "transaction overlay install failed");
            }
        }
    }
}

void Database::validate_search_mode(const std::string &mode) const {
    std::string lowered = lower_ascii(mode);
    if (lowered != "exact" && lowered != "ann") {
        fail("invalid_search_mode", "search_mode must be exact or ann");
    }
}

ExecResult Database::execute(const std::string &sql,
                             const std::string &search_mode) {
    if (poisoned_) {
        fail("storage_error",
             "database is unavailable after failed log cleanup");
    }
    Statement statement = parse_sql(sql);
    if (auto *create_table = std::get_if<CreateTableStmt>(&statement)) {
        return execute_create_table(*create_table);
    }
    if (auto *create_index = std::get_if<CreateIndexStmt>(&statement)) {
        return execute_create_index(*create_index);
    }
    if (auto *insert = std::get_if<InsertStmt>(&statement)) {
        return execute_insert(*insert);
    }
    if (auto *select = std::get_if<SelectStmt>(&statement)) {
        return execute_select(*select, search_mode);
    }
    if (auto *update = std::get_if<UpdateStmt>(&statement)) {
        return execute_update(*update);
    }
    if (auto *remove = std::get_if<DeleteStmt>(&statement)) {
        return execute_delete(*remove);
    }
    if (auto *tx = std::get_if<TxStmt>(&statement)) {
        return execute_transaction(*tx);
    }
    fail("unsupported_sql", "unsupported SQL statement");
}


Value Database::convert_literal(const ColumnDef &column,
                                const Literal &literal,
                                bool enforce_varchar_length,
                                bool enforce_vector_dimension) const {
    Value value;
    value.type = column.type;
    if (column.type == ColumnType::BigInt) {
        if (literal.kind != Literal::Kind::Integer) {
            fail("type_mismatch", "BIGINT column requires an integer literal");
        }
        value.integer = literal.integer;
        return value;
    }
    if (literal.kind != Literal::Kind::String) {
        fail("type_mismatch", "text/vector column requires a string literal");
    }
    if (column.type == ColumnType::Varchar) {
        std::vector<char32_t> decoded;
        if (!utf8_decode(literal.text, decoded)) {
            fail("invalid_utf8", "VARCHAR value is not valid UTF-8");
        }
        if (enforce_varchar_length && decoded.size() > column.parameter) {
            fail("value_too_long", "VARCHAR value exceeds declared length");
        }
        value.text = literal.text;
        return value;
    }
    std::string error;
    if (!parse_vector_literal(literal.text, value.vector, error,
                              column.parameter)) {
        fail("invalid_vector", error.empty() ? "invalid vector literal" : error);
    }
    if (enforce_vector_dimension &&
        value.vector.size() != column.parameter) {
        fail("dimension_mismatch", "vector dimension does not match column");
    }
    return value;
}

Row Database::build_insert_row(const Table &table,
                               const std::vector<std::string> &columns,
                               const std::vector<Literal> &literals) const {
    Row row;
    row.values.resize(table.columns.size());
    std::vector<bool> filled(table.columns.size(), false);
    if (columns.empty()) {
        if (literals.size() != table.columns.size()) {
            fail("invalid_value", "INSERT row has the wrong number of values");
        }
        for (size_t i = 0; i < table.columns.size(); ++i) {
            row.values[i] = convert_literal(table.columns[i], literals[i], true,
                                            true);
            filled[i] = true;
        }
    } else {
        if (literals.size() != columns.size()) {
            fail("invalid_value", "INSERT column/value counts differ");
        }
        for (size_t i = 0; i < columns.size(); ++i) {
            uint32_t index = resolve_column(table, columns[i]);
            if (filled[index]) {
                fail("duplicate_column", "duplicate column in INSERT list");
            }
            row.values[index] =
                convert_literal(table.columns[index], literals[i], true, true);
            filled[index] = true;
        }
        for (size_t i = 0; i < table.columns.size(); ++i) {
            if (!filled[i]) {
                fail("missing_column", "INSERT must provide every column value");
            }
        }
    }
    row.pk = row.values[table.pk_index].integer;
    return row;
}

namespace {

int compare_values(const Value &a, const Value &b) {
    if (a.type != b.type) {
        fail("type_mismatch", "comparison between different types");
    }
    if (a.type == ColumnType::BigInt) {
        if (a.integer < b.integer) return -1;
        if (a.integer > b.integer) return 1;
        return 0;
    }
    if (a.type == ColumnType::Varchar) {
        return compare_utf8(a.text, b.text);
    }
    fail("unsupported_sql", "vector columns cannot be compared directly");
}

bool apply_comparison(int cmp, CompareOp op) {
    switch (op) {
        case CompareOp::Eq: return cmp == 0;
        case CompareOp::Ne: return cmp != 0;
        case CompareOp::Lt: return cmp < 0;
        case CompareOp::Le: return cmp <= 0;
        case CompareOp::Gt: return cmp > 0;
        case CompareOp::Ge: return cmp >= 0;
    }
    return false;
}

CompareOp reverse_comparison(CompareOp op) {
    switch (op) {
        case CompareOp::Eq: return CompareOp::Eq;
        case CompareOp::Ne: return CompareOp::Ne;
        case CompareOp::Lt: return CompareOp::Gt;
        case CompareOp::Le: return CompareOp::Ge;
        case CompareOp::Gt: return CompareOp::Lt;
        case CompareOp::Ge: return CompareOp::Le;
    }
    return CompareOp::Eq;
}

}  // namespace

std::vector<Database::ResolvedCondition> Database::resolve_condition(
    const Table &table, const Condition &condition) const {
    std::vector<ResolvedCondition> resolved;
    resolved.reserve(condition.size());
    for (const LeafCondition &leaf : condition) {
        ResolvedCondition item;
        const Operand *column_operand = nullptr;
        const Operand *literal_operand = nullptr;
        if (leaf.left.is_column) {
            column_operand = &leaf.left;
            literal_operand = &leaf.right;
            item.op = leaf.op;
        } else {
            column_operand = &leaf.right;
            literal_operand = &leaf.left;
            item.op = reverse_comparison(leaf.op);
        }
        item.column = resolve_column(table, column_operand->column);
        const ColumnDef &column = table.columns[item.column];
        if (column.type == ColumnType::Vector) {
            fail("unsupported_sql", "vector columns cannot be used in WHERE");
        }
        item.literal = convert_literal(column, literal_operand->literal, false, true);
        resolved.push_back(std::move(item));
    }
    return resolved;
}

bool Database::evaluate_condition(
    const std::vector<ResolvedCondition> &condition, const Row &row) const {
    for (const ResolvedCondition &item : condition) {
        int cmp = compare_values(row.values[item.column], item.literal);
        if (!apply_comparison(cmp, item.op)) return false;
    }
    return true;
}

ExecResult Database::execute_create_table(const CreateTableStmt &stmt) {
    if (tx_active_) {
        fail("unsupported_in_transaction",
             "CREATE TABLE inside an explicit transaction is not supported");
    }
    if (find_table(stmt.table) != nullptr) {
        if (stmt.if_not_exists) return ExecResult();
        fail("table_exists", "table already exists: " + stmt.table);
    }
    if (stmt.columns.size() > kMaxTableColumns) {
        fail("invalid_table_definition", "too many columns");
    }
    Table table;
    table.id = next_table_id_;
    table.name = stmt.table;
    table.columns.reserve(stmt.columns.size());
    for (const SqlColumnSpec &spec : stmt.columns) {
        ColumnDef def;
        def.name = spec.name;
        def.parameter = spec.parameter;
        def.primary = spec.primary;
        if (spec.type == SqlType::BigInt) {
            def.type = ColumnType::BigInt;
        } else if (spec.type == SqlType::Varchar) {
            def.type = ColumnType::Varchar;
        } else if (spec.type == SqlType::Vector) {
            def.type = ColumnType::Vector;
        } else {
            fail("unsupported_type", "unsupported column type");
        }
        table.columns.push_back(std::move(def));
    }
    if (table.name.size() > 65535) {
        fail("invalid_table_definition", "table name is too long");
    }
    int inline_primary = -1;
    int vector_count = 0;
    for (size_t i = 0; i < table.columns.size(); ++i) {
        ColumnDef &column = table.columns[i];
        if (column.name.empty()) {
            fail("invalid_table_definition", "empty column name");
        }
        if (column.type != ColumnType::BigInt &&
            column.type != ColumnType::Varchar &&
            column.type != ColumnType::Vector) {
            fail("unsupported_type", "unsupported column type");
        }
        if (column.primary) {
            if (inline_primary != -1) {
                fail("invalid_table_definition", "multiple primary key columns");
            }
            inline_primary = static_cast<int>(i);
        }
        if (column.type == ColumnType::Vector) {
            ++vector_count;
            table.vector_index = static_cast<int>(i);
        }
        std::string normalized = lower_ascii(column.name);
        if (table.column_by_name.find(normalized) != table.column_by_name.end()) {
            fail("duplicate_column", "duplicate column name: " + column.name);
        }
        table.column_by_name[normalized] = static_cast<uint32_t>(i);
    }
    int table_primary = -1;
    if (!stmt.table_primary_key.empty()) {
        table_primary = static_cast<int>(
            resolve_column(table, stmt.table_primary_key));
    }
    if (inline_primary != -1 && table_primary != -1 &&
        inline_primary != table_primary) {
        fail("invalid_table_definition", "conflicting primary key definitions");
    }
    int primary = inline_primary != -1 ? inline_primary : table_primary;
    if (primary == -1) {
        fail("invalid_table_definition", "table requires one BIGINT primary key");
    }
    if (table.columns[static_cast<size_t>(primary)].type != ColumnType::BigInt) {
        fail("invalid_table_definition", "primary key must be BIGINT");
    }
    if (vector_count > 1) {
        fail("invalid_table_definition",
             "a table can have at most one VECTOR column");
    }
    for (ColumnDef &column : table.columns) column.primary = false;
    table.columns[static_cast<size_t>(primary)].primary = true;
    table.pk_index = static_cast<uint32_t>(primary);
    if (vector_count == 1) {
        for (size_t i = 0; i < table.columns.size(); ++i) {
            if (table.columns[i].type == ColumnType::Vector) {
                table.vector_index = static_cast<int>(i);
                break;
            }
        }
    } else {
        table.vector_index = -1;
    }
    commit_table(table);
    return ExecResult();
}

ExecResult Database::execute_create_index(const CreateIndexStmt &stmt) {
    if (tx_active_) {
        fail("unsupported_in_transaction",
             "CREATE VECTOR INDEX inside an explicit transaction is not supported");
    }
    Table *table = find_table(stmt.table);
    if (table == nullptr) fail("table_not_found", "table not found: " + stmt.table);
    uint32_t column = resolve_column(*table, stmt.column);
    if (table->columns[column].type != ColumnType::Vector) {
        fail("type_mismatch", "vector index requires a VECTOR column");
    }
    std::string normalized = lower_ascii(stmt.index);
    for (const IndexDef &index : table->indexes) {
        if (lower_ascii(index.name) == normalized) {
            fail("index_exists", "index already exists: " + stmt.index);
        }
    }
    IndexDef index;
    index.name = stmt.index;
    index.column = column;
    size_t table_index = table_by_name_.at(lower_ascii(stmt.table));
    commit_index(*table, index, table_index);
    ensure_index_ready(*table);
    return ExecResult();
}

ExecResult Database::execute_insert(const InsertStmt &stmt) {
    Table *table = find_table(stmt.table);
    if (table == nullptr) fail("table_not_found", "table not found: " + stmt.table);
    // One reserved row vector is sorted by primary key.  All parsing/type/
    // width checks and duplicate/visibility checks complete before any
    // table or transaction state changes.
    std::vector<Row> rows;
    rows.reserve(stmt.rows.size());
    for (const auto &literals : stmt.rows) {
        rows.push_back(build_insert_row(*table, stmt.columns, literals));
    }
    std::sort(rows.begin(), rows.end(), [](const Row &a, const Row &b) {
        return a.pk < b.pk;
    });
    for (size_t i = 1; i < rows.size(); ++i) {
        if (rows[i - 1].pk == rows[i].pk) {
            fail("duplicate_key", "duplicate primary key in INSERT");
        }
    }
    for (const Row &row : rows) {
        if (visible_exists(*table, row.pk)) {
            fail("duplicate_key", "duplicate primary key");
        }
    }
    ExecResult result;
    result.has_affected = true;
    result.affected = static_cast<int64_t>(rows.size());
    if (rows.empty()) return result;

    if (tx_active_) {
        // Build every statement-local overlay node before touching the
        // transaction.  The final install is either a no-throw move
        // assignment (existing key, including a DELETE tombstone) or a
        // no-allocation map-node transfer (new key).  A validation failure
        // above therefore leaves all prior transaction changes untouched.
        std::map<int64_t, Change> statement_changes;
        for (Row &row : rows) {
            const int64_t key = row.pk;
            Change change;
            change.deleted = false;
            change.row = std::move(row);
            statement_changes.emplace(key, std::move(change));
        }
        install_overlay_changes(table->id, statement_changes);
        return result;
    }

    // Autocommit: stage live-map nodes before durability, stream encoded
    // records through the bounded WAL buffer, then install offsets without a
    // row copy or a deep-copied map<PK, Change>.
    size_t wal_capacity = kHeaderSize + 4;  // commit marker
    bool wal_large = false;
    for (const Row &row : rows) {
        const size_t payload = encoded_put_payload_size(*table, row);
        const size_t record = kHeaderSize + payload;
        if (record > kWalBatchLimitBytes) {
            wal_large = true;
        } else if (!wal_large) {
            if (record > kWalBatchLimitBytes - wal_capacity) {
                wal_large = true;
            } else {
                wal_capacity += record;
            }
        }
    }
    compact_invalidate();
    std::vector<int64_t> staged;
    staged.reserve(rows.size());
    std::vector<uint64_t> offsets;
    offsets.reserve(rows.size());
    table->live.reserve(table->live.size() + rows.size());
    table->refs.reserve(table->refs.size() + rows.size());
    try {
        for (const Row &row : rows) {
            auto live = table->live.find(row.pk);
            if (live == table->live.end()) {
                table->live.emplace(row.pk, 0);
                staged.push_back(row.pk);
            }
        }
    } catch (...) {
        for (int64_t key : staged) table->live.erase(key);
        throw;
    }
    try {
        wal_begin(wal_large ? kWalBatchLimitBytes : wal_capacity);
        for (const Row &row : rows) {
            std::string payload = encode_put(*table, row);
            offsets.push_back(wal_append_record(kRowPutRecord, payload));
        }
        wal_append_commit();
        wal_finish();
    } catch (...) {
        const bool cleaned = wal_abort();
        if (cleaned) {
            for (int64_t key : staged) table->live.erase(key);
        }
        throw;
    }
    try {
        for (size_t i = 0; i < rows.size(); ++i) {
            apply_staged_put(*table, rows[i].pk, offsets[i]);
        }
    } catch (...) {
        fail_stop_after_durable();
        fail("storage_error",
             "in-memory INSERT apply failed after durable commit");
    }
    return result;
}

ExecResult Database::execute_update(const UpdateStmt &stmt) {
    Table *table = find_table(stmt.table);
    if (table == nullptr) fail("table_not_found", "table not found: " + stmt.table);
    std::vector<std::pair<uint32_t, Value>> sets;
    std::set<uint32_t> set_columns;
    for (const auto &assignment : stmt.sets) {
        uint32_t column = resolve_column(*table, assignment.first);
        if (column == table->pk_index) {
            fail("unsupported_primary_key_update",
                 "updating the primary key is not supported");
        }
        if (!set_columns.insert(column).second) {
            fail("duplicate_column", "duplicate column in UPDATE SET");
        }
        const ColumnDef &definition = table->columns[column];
        Value value = convert_literal(definition, assignment.second, true, true);
        sets.emplace_back(column, std::move(value));
    }
    std::vector<ResolvedCondition> condition =
        resolve_condition(*table, stmt.has_where ? stmt.where : Condition());
    std::map<int64_t, Change> changes;
    int64_t affected = 0;
    for_each_visible_row(*table, [&](const Row &row) {
        if (!evaluate_condition(condition, row)) return true;
        Row updated = row;
        for (const auto &assignment : sets) {
            updated.values[assignment.first] = assignment.second;
        }
        Change change;
        change.deleted = false;
        change.row = std::move(updated);
        changes[change.row.pk] = std::move(change);
        ++affected;
        return true;
    });
    if (!changes.empty()) {
        if (tx_active_) {
            install_overlay_changes(table->id, changes);
        } else {
            size_t table_index = table_by_name_.at(lower_ascii(stmt.table));
            commit_row_changes(*table, changes, table_index);
        }
    }
    ExecResult result;
    result.has_affected = true;
    result.affected = affected;
    return result;
}

ExecResult Database::execute_delete(const DeleteStmt &stmt) {
    Table *table = find_table(stmt.table);
    if (table == nullptr) fail("table_not_found", "table not found: " + stmt.table);
    std::vector<ResolvedCondition> condition =
        resolve_condition(*table, stmt.has_where ? stmt.where : Condition());
    std::map<int64_t, Change> changes;
    for_each_visible_row(*table, [&](const Row &row) {
        if (!evaluate_condition(condition, row)) return true;
        Change change;
        change.deleted = true;
        changes[row.pk] = std::move(change);
        return true;
    });
    const int64_t affected = static_cast<int64_t>(changes.size());
    if (!changes.empty()) {
        if (tx_active_) {
            install_overlay_changes(table->id, changes);
        } else {
            size_t table_index = table_by_name_.at(lower_ascii(stmt.table));
            commit_row_changes(*table, changes, table_index);
        }
    }
    ExecResult result;
    result.has_affected = true;
    result.affected = affected;
    return result;
}

ExecResult Database::execute_transaction(const TxStmt &stmt) {
    if (stmt.kind == TxStmt::Kind::Begin) {
        if (tx_active_) {
            fail("transaction_already_active", "explicit transaction already active");
        }
        tx_active_ = true;
        tx_changes_.clear();
        return ExecResult();
    }
    if (stmt.kind == TxStmt::Kind::Rollback) {
        tx_active_ = false;
        tx_changes_.clear();
        return ExecResult();
    }
    // COMMIT.  All changes from all tables are written as one framed
    // transaction and are applied only after the commit marker is durable.
    if (!tx_active_) return ExecResult();
    struct ApplyItem {
        Table *table = nullptr;
        int64_t key = 0;
        bool put = false;
        uint64_t offset = 0;
    };
    struct StagedKey {
        Table *table = nullptr;
        int64_t key = 0;
    };
    size_t item_count = 0;
    size_t put_count = 0;
    size_t wal_capacity = kHeaderSize + 4;  // commit marker
    bool wal_large = false;
    for (const auto &table_entry : tx_changes_) {
        if (table_entry.second.size() >
            std::numeric_limits<uint32_t>::max() - item_count) {
            fail("storage_error", "transaction record count exhausted");
        }
        item_count += table_entry.second.size();
        Table &table = table_by_id(table_entry.first);
        for (const auto &change : table_entry.second) {
            if (!change.second.deleted) ++put_count;
            const size_t payload = change.second.deleted
                                       ? 12
                                       : encoded_put_payload_size(
                                             table, change.second.row);
            const size_t record = kHeaderSize + payload;
            if (record > kWalBatchLimitBytes) {
                wal_large = true;
            } else if (!wal_large) {
                if (record > kWalBatchLimitBytes - wal_capacity) {
                    wal_large = true;
                } else {
                    wal_capacity += record;
                }
            }
        }
    }
    if (item_count == 0) {
        tx_active_ = false;
        tx_changes_.clear();
        return ExecResult();
    }
    std::vector<ApplyItem> applies;
    std::vector<StagedKey> staged;
    applies.reserve(item_count);
    staged.reserve(put_count);
    compact_invalidate();
    try {
        // Reserve all destination capacity and create all new live-map nodes
        // before the durable write.  The post-durable apply then only assigns
        // offsets and appends reserved refs.
        for (const auto &table_entry : tx_changes_) {
            Table &table = table_by_id(table_entry.first);
            size_t table_puts = 0;
            for (const auto &change : table_entry.second) {
                if (!change.second.deleted) ++table_puts;
            }
            table.live.reserve(table.live.size() + table_puts);
            table.refs.reserve(table.refs.size() + table_puts);
            for (const auto &change : table_entry.second) {
                ApplyItem apply;
                apply.table = &table;
                apply.key = change.first;
                apply.put = !change.second.deleted;
                if (apply.put &&
                    table.live.find(apply.key) == table.live.end()) {
                    table.live.emplace(apply.key, 0);
                    staged.push_back(StagedKey{&table, apply.key});
                }
                applies.push_back(apply);
            }
        }
    } catch (...) {
        for (const StagedKey &entry : staged) {
            entry.table->live.erase(entry.key);
        }
        throw;
    }
    try {
        wal_begin(wal_large ? kWalBatchLimitBytes : wal_capacity);
        size_t index = 0;
        for (const auto &table_entry : tx_changes_) {
            Table &table = table_by_id(table_entry.first);
            for (const auto &change : table_entry.second) {
                std::string payload;
                uint32_t type = 0;
                if (change.second.deleted) {
                    type = kRowDeleteRecord;
                    payload = encode_delete(table.id, change.first);
                } else {
                    type = kRowPutRecord;
                    payload = encode_put(table, change.second.row);
                }
                applies[index].offset = wal_append_record(type, payload);
                ++index;
            }
        }
        wal_append_commit();
        wal_finish();
    } catch (...) {
        const bool cleaned = wal_abort();
        if (cleaned) {
            for (const StagedKey &entry : staged) {
                entry.table->live.erase(entry.key);
            }
        }
        throw;
    }
    try {
        for (const ApplyItem &apply : applies) {
            if (apply.put) {
                apply_staged_put(*apply.table, apply.key, apply.offset);
            } else {
                apply_row_delete(*apply.table, apply.key);
            }
        }
        for (Table &table : tables_) compact_refs(table);
    } catch (...) {
        fail_stop_after_durable();
        fail("storage_error",
             "in-memory transaction apply failed after durable commit");
    }
    tx_active_ = false;
    tx_changes_.clear();
    return ExecResult();
}

void Database::ensure_index_ready(const Table &table) const {
    for (const IndexDef &index : table.indexes) {
        if (index.column >= table.columns.size() ||
            table.columns[index.column].type != ColumnType::Vector) {
            fail("storage_error", "vector index metadata is inconsistent");
        }
    }
}

Database::SelectPlan Database::build_select_plan(
    const SelectStmt &stmt, const std::string &search_mode) const {
    validate_search_mode(search_mode);
    SelectPlan plan;
    plan.table = find_table(stmt.table);
    if (plan.table == nullptr) {
        fail("table_not_found", "table not found: " + stmt.table);
    }
    const Table &table = *plan.table;
    for (const SelectItem &item : stmt.items) {
        if (item.kind == SelectItem::Kind::Star) {
            if (item.has_alias) {
                fail("unsupported_sql", "SELECT * cannot have an alias");
            }
            for (size_t i = 0; i < table.columns.size(); ++i) {
                SelectPlan::Output output;
                output.column = static_cast<uint32_t>(i);
                output.name = table.columns[i].name;
                plan.outputs.push_back(std::move(output));
                plan.columns.push_back(table.columns[i].name);
            }
            continue;
        }
        if (item.kind == SelectItem::Kind::Column) {
            SelectPlan::Output output;
            output.column = resolve_column(table, item.name);
            output.name = item.has_alias ? item.alias : table.columns[output.column].name;
            plan.outputs.push_back(std::move(output));
            plan.columns.push_back(plan.outputs.back().name);
            continue;
        }
        SelectPlan::Output output;
        output.distance = true;
        output.column = resolve_column(table, item.name);
        if (table.columns[output.column].type != ColumnType::Vector) {
            fail("type_mismatch", "L2_DISTANCE requires a VECTOR column");
        }
        std::string error;
        if (!parse_vector_literal(item.vector_text, output.query, error,
                                  table.columns[output.column].parameter)) {
            fail("invalid_vector", error.empty() ? "invalid query vector" : error);
        }
        if (output.query.size() != table.columns[output.column].parameter) {
            fail("dimension_mismatch", "query vector dimension does not match column");
        }
        output.name = item.has_alias
                          ? item.alias
                          : join_vector_text(table.columns[output.column].name,
                                             item.vector_text);
        plan.outputs.push_back(std::move(output));
        plan.columns.push_back(plan.outputs.back().name);
    }
    if (plan.outputs.empty()) {
        fail("syntax_error", "SELECT requires at least one expression");
    }
    plan.condition = resolve_condition(
        table, stmt.has_where ? stmt.where : Condition());
    for (const OrderSpec &order : stmt.order) {
        SelectPlan::Order resolved;
        resolved.descending = order.descending;
        std::string normalized = lower_ascii(order.name);
        bool found_output = false;
        for (size_t i = 0; i < plan.outputs.size(); ++i) {
            if (lower_ascii(plan.outputs[i].name) == normalized) {
                if (!plan.outputs[i].distance &&
                    table.columns[plan.outputs[i].column].type ==
                        ColumnType::Vector) {
                    fail("unsupported_sql", "cannot ORDER BY a VECTOR column");
                }
                resolved.from_output = true;
                resolved.output_index = i;
                found_output = true;
                break;
            }
        }
        if (!found_output) {
            resolved.column = resolve_column(table, order.name);
            if (table.columns[resolved.column].type == ColumnType::Vector) {
                fail("unsupported_sql", "cannot ORDER BY a VECTOR column");
            }
            // If the same column is selected under an alias, ORDER BY the
            // schema name still refers to the table column.
        }
        plan.order.push_back(resolved);
    }
    plan.has_limit = stmt.has_limit;
    plan.limit = stmt.limit;
    return plan;
}

double Database::l2_distance(const std::vector<float> &a,
                             const std::vector<float> &b) {
    if (a.size() != b.size()) {
        fail("dimension_mismatch", "vector dimension mismatch in distance");
    }
    double sum = 0.0;
    for (size_t i = 0; i < a.size(); ++i) {
        double difference = static_cast<double>(a[i]) - static_cast<double>(b[i]);
        sum += difference * difference;
    }
    double result = std::sqrt(sum);
    if (!std::isfinite(result)) {
        fail("value_out_of_range", "distance is not a finite number");
    }
    return result;
}

std::vector<OutValue> Database::evaluate_output(const SelectPlan &plan,
                                                const Row &row) const {
    std::vector<OutValue> values;
    values.reserve(plan.outputs.size());
    for (const SelectPlan::Output &output : plan.outputs) {
        OutValue value;
        if (output.distance) {
            value.kind = OutValue::Kind::Double;
            value.real = l2_distance(row.values[output.column].vector, output.query);
        } else {
            const Value &source = row.values[output.column];
            if (source.type == ColumnType::BigInt) {
                value.kind = OutValue::Kind::Integer;
                value.integer = source.integer;
            } else if (source.type == ColumnType::Varchar) {
                value.kind = OutValue::Kind::String;
                value.text = source.text;
            } else {
                value.kind = OutValue::Kind::Vector;
                value.vector = source.vector;
            }
        }
        values.push_back(std::move(value));
    }
    return values;
}

bool Database::compact_filter_supported(
    const Table &table,
    const std::vector<ResolvedCondition> &condition) const {
    for (const ResolvedCondition &item : condition) {
        if (item.column == table.pk_index) continue;
        if (item.column >= table.columns.size()) return false;
        const ColumnDef &column = table.columns[item.column];
        if (column.type == ColumnType::BigInt) continue;
        if (column.type == ColumnType::Varchar) continue;
        return false;
    }
    return true;
}

bool Database::compact_filter_match(const Table &table,
                                    const CompactCache &cache,
                                    const ResolvedCondition &condition,
                                    size_t row) const {
    int comparison = 0;
    if (condition.column == table.pk_index) {
        if (condition.literal.type != ColumnType::BigInt) {
            fail("type_mismatch", "PK comparison type mismatch");
        }
        if (cache.pks[row] < condition.literal.integer) comparison = -1;
        else if (cache.pks[row] > condition.literal.integer) comparison = 1;
    } else {
        const CompactScalarColumn *stored = nullptr;
        for (const CompactScalarColumn &candidate : cache.scalars) {
            if (candidate.column == condition.column) {
                stored = &candidate;
                break;
            }
        }
        if (stored == nullptr) {
            fail("storage_error", "compact cache predicate column missing");
        }
        if (stored->type == ColumnType::BigInt) {
            if (condition.literal.type != ColumnType::BigInt) {
                fail("type_mismatch", "BIGINT comparison type mismatch");
            }
            if (stored->integers[row] < condition.literal.integer) {
                comparison = -1;
            } else if (stored->integers[row] > condition.literal.integer) {
                comparison = 1;
            }
        } else if (stored->type == ColumnType::Varchar) {
            if (condition.literal.type != ColumnType::Varchar) {
                fail("type_mismatch", "VARCHAR comparison type mismatch");
            }
            comparison = compare_utf8(stored->texts[row],
                                      condition.literal.text);
        } else {
            fail("storage_error", "invalid compact scalar type");
        }
    }
    return apply_comparison(comparison, condition.op);
}

bool Database::CompactEqualityIndex::lookup_int(int64_t value,
                                                uint32_t &group) const {
    if (type != ColumnType::BigInt || buckets.empty()) return false;
    const size_t mask = buckets.size() - 1;
    size_t slot = static_cast<size_t>(
                      mix_u64(static_cast<uint64_t>(value))) & mask;
    for (size_t probes = 0; probes < buckets.size(); ++probes) {
        const uint32_t encoded = buckets[slot];
        if (encoded == 0) return false;
        const uint32_t candidate = encoded - 1;
        if (candidate >= integer_keys.size()) return false;
        if (integer_keys[candidate] == value) {
            group = candidate;
            return true;
        }
        slot = (slot + 1) & mask;
    }
    return false;
}

bool Database::CompactEqualityIndex::lookup_text(
    const std::string &value, const CompactScalarColumn &scalar,
    uint32_t &group) const {
    if (type != ColumnType::Varchar || scalar.type != ColumnType::Varchar ||
        buckets.empty()) {
        return false;
    }
    const size_t mask = buckets.size() - 1;
    size_t slot = static_cast<size_t>(hash_bytes(value)) & mask;
    for (size_t probes = 0; probes < buckets.size(); ++probes) {
        const uint32_t encoded = buckets[slot];
        if (encoded == 0) return false;
        const uint32_t candidate = encoded - 1;
        if (candidate >= text_key_rows.size()) return false;
        const uint32_t row = text_key_rows[candidate];
        if (row >= scalar.texts.size()) return false;
        // Valid UTF-8 has a unique byte representation, so raw byte equality
        // is exactly the existing compare_utf8()==0 equality for stored and
        // validated VARCHAR values.  This lookup allocates nothing.
        if (scalar.texts[row] == value) {
            group = candidate;
            return true;
        }
        slot = (slot + 1) & mask;
    }
    return false;
}

size_t Database::CompactEqualityIndex::group_size(uint32_t group) const {
    if (group + 1 >= group_offsets.size()) return 0;
    const uint32_t start = group_offsets[group];
    const uint32_t end = group_offsets[group + 1];
    if (start > end || end > postings.size()) return 0;
    return static_cast<size_t>(end - start);
}

const Database::CompactEqualityIndex *Database::compact_equality(
    uint32_t column) const {
    for (const CompactEqualityIndex &index : compact_cache_.equality) {
        if (index.column == column) return &index;
    }
    return nullptr;
}

bool Database::build_equality_index(const CompactScalarColumn &scalar,
                                    size_t count,
                                    CompactEqualityIndex &index,
                                    size_t max_bytes,
                                    size_t &bytes) const {
    bytes = 0;
    if (count > std::numeric_limits<uint32_t>::max()) return false;
    if (scalar.type != ColumnType::BigInt &&
        scalar.type != ColumnType::Varchar) {
        return false;
    }
    if ((scalar.type == ColumnType::BigInt &&
         scalar.integers.size() != count) ||
        (scalar.type == ColumnType::Varchar &&
         scalar.texts.size() != count)) {
        return false;
    }
    const size_t max_size = std::numeric_limits<size_t>::max();
    auto mul = [&](size_t a, size_t b, size_t &out) -> bool {
        if (a != 0 && b > max_size / a) return false;
        out = a * b;
        return true;
    };
    auto add = [&](size_t &total, size_t value) -> bool {
        if (value > max_size - total) return false;
        total += value;
        return true;
    };
    index.column = scalar.column;
    index.type = scalar.type;

    // Admit the bounded order/postings array first.  It is filled once and
    // then moved into the final postings vector, so there is no second row
    // index array and no copy.
    size_t order_requested = 0;
    if (!mul(count, sizeof(uint32_t), order_requested) ||
        order_requested > max_bytes) {
        return false;
    }
    std::vector<uint32_t> order;
    order.reserve(count);
    for (size_t i = 0; i < count; ++i) {
        order.push_back(static_cast<uint32_t>(i));
    }
    size_t order_bytes = 0;
    if (!mul(order.capacity(), sizeof(uint32_t), order_bytes) ||
        order_bytes > max_bytes) {
        return false;
    }
    if (scalar.type == ColumnType::BigInt) {
        std::sort(order.begin(), order.end(), [&](uint32_t a, uint32_t b) {
            if (scalar.integers[a] != scalar.integers[b]) {
                return scalar.integers[a] < scalar.integers[b];
            }
            return a < b;
        });
    } else {
        // Raw byte lexicographic order preserves exact UTF-8 equality
        // grouping and allocates nothing.  Valid UTF-8 is uniquely encoded.
        std::sort(order.begin(), order.end(), [&](uint32_t a, uint32_t b) {
            const int comparison = scalar.texts[a].compare(scalar.texts[b]);
            if (comparison != 0) return comparison < 0;
            return a < b;
        });
    }

    // Preflight pass: determine the actual group count and the exact
    // capacities needed for every sidecar allocation.  No key/posting/bucket
    // storage has been allocated yet beyond the admitted order array.
    size_t group_count = 0;
    size_t position = 0;
    while (position < count) {
        size_t end = position + 1;
        if (scalar.type == ColumnType::BigInt) {
            const int64_t value = scalar.integers[order[position]];
            while (end < count && scalar.integers[order[end]] == value) ++end;
        } else {
            while (end < count &&
                   scalar.texts[order[position]] == scalar.texts[order[end]]) {
                ++end;
            }
        }
        ++group_count;
        position = end;
    }
    size_t wanted_buckets = 0;
    size_t bucket_capacity = 0;
    if (!mul(group_count, 2, wanted_buckets)) return false;
    if (wanted_buckets < 8) wanted_buckets = 8;
    if (!next_power_of_two(wanted_buckets, bucket_capacity)) return false;

    size_t predicted = sizeof(CompactEqualityIndex) + 64;
    size_t part = 0;
    if (!add(predicted, order_bytes) ||
        !mul(group_count + 1, sizeof(uint32_t), part) ||
        !add(predicted, part) ||
        (scalar.type == ColumnType::BigInt
             ? (!mul(group_count, sizeof(int64_t), part) ||
                !add(predicted, part))
             : (!mul(group_count, sizeof(uint32_t), part) ||
                !add(predicted, part))) ||
        !mul(bucket_capacity, sizeof(uint32_t), part) ||
        !add(predicted, part)) {
        return false;
    }
    if (predicted > max_bytes) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
        ++mvdb_stage1_equality_preflight_rejects;
        mvdb_stage1_equality_reject_need = predicted;
        mvdb_stage1_equality_reject_budget = max_bytes;
        mvdb_stage1_equality_order_requested = order_requested;
#endif
        return false;
    }

    // Allocate exactly by group count, then fill without subsequent growth.
    index.group_offsets.reserve(group_count + 1);
    if (scalar.type == ColumnType::BigInt) {
        index.integer_keys.reserve(group_count);
    } else {
        index.text_key_rows.reserve(group_count);
    }
    position = 0;
    while (position < count) {
        size_t end = position + 1;
        if (scalar.type == ColumnType::BigInt) {
            const int64_t value = scalar.integers[order[position]];
            while (end < count && scalar.integers[order[end]] == value) ++end;
            index.integer_keys.push_back(value);
        } else {
            while (end < count &&
                   scalar.texts[order[position]] == scalar.texts[order[end]]) {
                ++end;
            }
            index.text_key_rows.push_back(order[position]);
        }
        index.group_offsets.push_back(
            static_cast<uint32_t>(position));
        position = end;
    }
    index.group_offsets.push_back(static_cast<uint32_t>(count));
    index.postings = std::move(order);
    index.buckets.assign(bucket_capacity, 0);
    const size_t mask = bucket_capacity - 1;
    for (size_t group = 0; group < group_count; ++group) {
        uint64_t hash = 0;
        if (scalar.type == ColumnType::BigInt) {
            hash = mix_u64(static_cast<uint64_t>(index.integer_keys[group]));
        } else {
            hash = hash_bytes(scalar.texts[index.text_key_rows[group]]);
        }
        size_t slot = static_cast<size_t>(hash) & mask;
        while (index.buckets[slot] != 0) {
            slot = (slot + 1) & mask;
        }
        index.buckets[slot] = static_cast<uint32_t>(group + 1);
    }

    // Charge actual capacities after all reserves.  On the pinned GNU
    // library these reserve/assign calls allocate exactly their request; any
    // unexpected capacity increase still fails closed below rather than
    // publishing an unaccounted sidecar.
    size_t cost = sizeof(CompactEqualityIndex) + 64;
    if (!mul(index.integer_keys.capacity(), sizeof(int64_t), part) ||
        !add(cost, part) ||
        !mul(index.text_key_rows.capacity(), sizeof(uint32_t), part) ||
        !add(cost, part) ||
        !mul(index.buckets.capacity(), sizeof(uint32_t), part) ||
        !add(cost, part) ||
        !mul(index.group_offsets.capacity(), sizeof(uint32_t), part) ||
        !add(cost, part) ||
        !mul(index.postings.capacity(), sizeof(uint32_t), part) ||
        !add(cost, part) ||
        cost > max_bytes) {
        return false;
    }
    bytes = cost;
    return true;
}

bool Database::build_equality_indexes(CompactCache &cache, size_t max_bytes,
                                      size_t &bytes) const {
    bytes = 0;
    const size_t count = cache.pks.size();
    size_t predicted_meta = 0;
    if (cache.scalars.size() >
        std::numeric_limits<size_t>::max() / sizeof(CompactEqualityIndex)) {
        return false;
    }
    predicted_meta = cache.scalars.size() * sizeof(CompactEqualityIndex);
    if (predicted_meta > max_bytes) return false;
    cache.equality.clear();
    cache.equality.reserve(cache.scalars.size());
    size_t total = cache.equality.capacity() * sizeof(CompactEqualityIndex);
    if (total > max_bytes) return false;
    for (const CompactScalarColumn &scalar : cache.scalars) {
        if (total > max_bytes) return false;
        CompactEqualityIndex index;
        size_t one = 0;
        if (!build_equality_index(scalar, count, index, max_bytes - total,
                                  one)) {
            return false;
        }
        if (one > max_bytes - total) return false;
        total += one;
        cache.equality.push_back(std::move(index));
    }
    bytes = total;
    return true;
}

bool Database::compact_build(const Table &table, uint32_t vector_column,
                              const std::vector<uint32_t> &scalar_columns) {
    if (tx_active_ || compact_building_) return false;
    if (vector_column >= table.columns.size() ||
        table.columns[vector_column].type != ColumnType::Vector) {
        return false;
    }
    for (size_t i = 0; i < scalar_columns.size(); ++i) {
        uint32_t column_id = scalar_columns[i];
        if (column_id >= table.columns.size() || column_id == table.pk_index) {
            return false;
        }
        const ColumnDef &column = table.columns[column_id];
        if (column.type != ColumnType::BigInt &&
            column.type != ColumnType::Varchar) {
            return false;
        }
        if (i > 0 && scalar_columns[i - 1] >= column_id) return false;
    }
    const uint32_t dim = table.columns[vector_column].parameter;
    const size_t count = table.live.size();
    const size_t max_size = std::numeric_limits<size_t>::max();
    auto mul = [&](size_t a, size_t b, size_t &out) -> bool {
        if (a != 0 && b > max_size / a) return false;
        out = a * b;
        return true;
    };
    auto add = [&](size_t &total, size_t value) -> bool {
        if (value > max_size - total) return false;
        total += value;
        return true;
    };
    auto set_negative = [&]() {
        compact_clear_data();
        compact_record_negative(table.id, vector_column, scalar_columns);
    };
    size_t base = sizeof(CompactCache) + 512;
    size_t part = 0;
    if (!mul(count, 8, part) || !add(base, part) || !mul(count, 8, part) ||
        !add(base, part) || !mul(count, dim, part) ||
        !mul(part, sizeof(float), part) || !add(base, part) ||
        !mul(count, 32, part) || !add(base, part) ||
        !mul(scalar_columns.size(), sizeof(CompactScalarColumn), part) ||
        !add(base, part)) {
        set_negative();
        return false;
    }
    for (uint32_t column_id : scalar_columns) {
        const ColumnDef &column = table.columns[column_id];
        if (column.type == ColumnType::BigInt) {
            if (!mul(count, sizeof(int64_t), part) || !add(base, part)) {
                set_negative();
                return false;
            }
        } else if (!mul(count, sizeof(std::string), part) ||
                   !add(base, part)) {
            set_negative();
            return false;
        }
    }
    if (base > kCompactCacheLimitBytes) {
        set_negative();
        return false;
    }
    compact_clear_data();
    compact_building_ = true;
    row_cache_trim_to(kRowCacheCompactLimitBytes);
    try {
        CompactCache built;
        built.valid = true;
        built.table_id = table.id;
        built.vector_column = vector_column;
        built.vector_dim = dim;
        built.pks.reserve(count);
        built.offsets.reserve(count);
        built.vectors.reserve(count * dim);
        built.scalars.reserve(scalar_columns.size());
        for (uint32_t column_id : scalar_columns) {
            const ColumnDef &column = table.columns[column_id];
            CompactScalarColumn scalar;
            scalar.column = column_id;
            scalar.type = column.type;
            if (column.type == ColumnType::BigInt) {
                scalar.integers.reserve(count);
            } else {
                scalar.texts.reserve(count);
            }
            built.scalars.push_back(std::move(scalar));
        }
        size_t cost = sizeof(CompactCache) + 512;
        if (!add(cost, built.pks.capacity() * sizeof(int64_t)) ||
            !add(cost, built.offsets.capacity() * sizeof(uint64_t)) ||
            !add(cost, built.vectors.capacity() * sizeof(float)) ||
            !add(cost, built.scalars.capacity() *
                          sizeof(CompactScalarColumn)) ||
            !add(cost, count * 32)) {
            set_negative();
            return false;
        }
        for (const CompactScalarColumn &scalar : built.scalars) {
            size_t capacity = 0;
            if (scalar.type == ColumnType::BigInt) {
                if (!mul(scalar.integers.capacity(), sizeof(int64_t), capacity) ||
                    !add(cost, capacity)) {
                    set_negative();
                    return false;
                }
            } else if (!mul(scalar.texts.capacity(), sizeof(std::string),
                            capacity) ||
                       !add(cost, capacity)) {
                set_negative();
                return false;
            }
        }
        if (cost > kCompactCacheLimitBytes) {
            set_negative();
            return false;
        }
        bool failed = false;
        for (const auto &entry : table.live) {
            Row row = read_row_uncached(table, entry.second);
            if (row.pk != entry.first) {
                fail("storage_error", "compact build PK mismatch");
            }
            const Value &vector_value = row.values[vector_column];
            if (vector_value.vector.size() != dim) {
                fail("storage_error", "compact build vector dimension mismatch");
            }
            size_t added = 0;
            for (const CompactScalarColumn &scalar : built.scalars) {
                if (scalar.type != ColumnType::Varchar) continue;
                size_t value_cost = 0;
                if (!add(value_cost, 32) ||
                    !add(value_cost,
                         row.values[scalar.column].text.capacity()) ||
                    !add(added, value_cost)) {
                    failed = true;
                    break;
                }
            }
            if (failed) break;
            if (cost > max_size - added ||
                cost + added > kCompactCacheLimitBytes) {
                failed = true;
                break;
            }
            cost += added;
            built.pks.push_back(row.pk);
            built.offsets.push_back(entry.second);
            built.vectors.insert(built.vectors.end(),
                                 vector_value.vector.begin(),
                                 vector_value.vector.end());
            for (CompactScalarColumn &scalar : built.scalars) {
                const Value &value = row.values[scalar.column];
                if (scalar.type == ColumnType::BigInt) {
                    scalar.integers.push_back(value.integer);
                } else {
                    scalar.texts.push_back(value.text);
                }
            }
        }
        if (failed || built.pks.size() != count) {
            set_negative();
            return false;
        }
        size_t equality_bytes = 0;
        if (cost > kCompactCacheLimitBytes ||
            !build_equality_indexes(
                built, kCompactCacheLimitBytes - cost, equality_bytes) ||
            !add(cost, equality_bytes) ||
            cost > kCompactCacheLimitBytes) {
            set_negative();
            return false;
        }
        built.bytes = cost;
        compact_cache_ = std::move(built);
        compact_building_ = false;
        // The compact view is now active: cap the coexisting full-row cache
        // at the distinct 2 MiB bound.  Pure row-cache trimming never frees
        // the compact view that winner projection may be using.
        row_cache_trim_to(kRowCacheCompactLimitBytes);
        if (compact_negative_matches(table.id, vector_column,
                                     scalar_columns)) {
            compact_negative_valid_ = false;
        }
        return true;
    } catch (const std::bad_alloc &) {
        set_negative();
        return false;
    } catch (...) {
        compact_invalidate();
        throw;
    }
}

bool Database::compact_extend(const Table &table,
                              const std::vector<uint32_t> &new_scalars,
                              const std::vector<uint32_t> &target_scalars) {
    if (tx_active_ || compact_building_ || !compact_cache_.valid ||
        compact_cache_.table_id != table.id || new_scalars.empty()) {
        return false;
    }
    const CompactCache &cache = compact_cache_;
    const uint32_t vector_column = cache.vector_column;
    for (size_t i = 0; i < new_scalars.size(); ++i) {
        uint32_t column_id = new_scalars[i];
        if (column_id >= table.columns.size() || column_id == table.pk_index) {
            return false;
        }
        const ColumnDef &column = table.columns[column_id];
        if (column.type != ColumnType::BigInt &&
            column.type != ColumnType::Varchar) {
            return false;
        }
        if (i > 0 && new_scalars[i - 1] >= column_id) return false;
        for (const CompactScalarColumn &existing : cache.scalars) {
            if (existing.column == column_id) return false;
        }
    }
    const size_t count = cache.pks.size();
    const size_t max_size = std::numeric_limits<size_t>::max();
    auto mul = [&](size_t a, size_t b, size_t &out) -> bool {
        if (a != 0 && b > max_size / a) return false;
        out = a * b;
        return true;
    };
    auto add = [&](size_t &total, size_t value) -> bool {
        if (value > max_size - total) return false;
        total += value;
        return true;
    };
    auto set_negative_keep = [&]() {
        compact_building_ = false;
        compact_record_negative(table.id, vector_column, target_scalars);
    };
    auto invalidate_keep_negative = [&]() {
        compact_clear_data();
        compact_negative_valid_ = false;
        compact_negative_scalar_count_ = 0;
    };
    if (cache.bytes > kCompactCacheLimitBytes ||
        table.live.size() != cache.pks.size()) {
        if (table.live.size() != cache.pks.size()) {
            invalidate_keep_negative();
        } else {
            set_negative_keep();
        }
        return false;
    }
    const size_t remaining = kCompactCacheLimitBytes - cache.bytes;
    size_t base = sizeof(CompactCache) + 512;
    size_t part = 0;
    if (!mul(new_scalars.size(), sizeof(CompactScalarColumn), part) ||
        !add(base, part) || !mul(count, 32, part) || !add(base, part)) {
        set_negative_keep();
        return false;
    }
    for (uint32_t column_id : new_scalars) {
        const ColumnDef &column = table.columns[column_id];
        if (column.type == ColumnType::BigInt) {
            if (!mul(count, sizeof(int64_t), part) || !add(base, part)) {
                set_negative_keep();
                return false;
            }
        } else if (!mul(count, sizeof(std::string), part) ||
                   !add(base, part)) {
            set_negative_keep();
            return false;
        }
    }
    if (base > remaining) {
        set_negative_keep();
        return false;
    }
    compact_building_ = true;
    row_cache_trim_to(kRowCacheCompactLimitBytes);
    try {
        std::vector<CompactScalarColumn> additions;
        additions.reserve(new_scalars.size());
        size_t scalar_temp_meta = 0;
        if (!mul(additions.capacity(), sizeof(CompactScalarColumn),
                 scalar_temp_meta)) {
            set_negative_keep();
            return false;
        }
        for (uint32_t column_id : new_scalars) {
            const ColumnDef &column = table.columns[column_id];
            CompactScalarColumn scalar;
            scalar.column = column_id;
            scalar.type = column.type;
            if (column.type == ColumnType::BigInt) {
                scalar.integers.reserve(count);
            } else {
                scalar.texts.reserve(count);
            }
            additions.push_back(std::move(scalar));
        }
        size_t added_cost = sizeof(CompactCache) + 512;
        if (!add(added_cost, count * 32)) {
            set_negative_keep();
            return false;
        }
        for (const CompactScalarColumn &scalar : additions) {
            size_t capacity = 0;
            if (scalar.type == ColumnType::BigInt) {
                if (!mul(scalar.integers.capacity(), sizeof(int64_t), capacity) ||
                    !add(added_cost, capacity)) {
                    set_negative_keep();
                    return false;
                }
            } else if (!mul(scalar.texts.capacity(), sizeof(std::string),
                            capacity) ||
                       !add(added_cost, capacity)) {
                set_negative_keep();
                return false;
            }
        }
        const size_t old_meta_capacity =
            compact_cache_.scalars.capacity();
        const size_t target_meta_size =
            compact_cache_.scalars.size() + additions.size();
        size_t needed_meta = 0;
        size_t new_scalar_buffer_bytes = 0;
        if (target_meta_size > old_meta_capacity) {
            if (!mul(target_meta_size - old_meta_capacity,
                     sizeof(CompactScalarColumn), needed_meta) ||
                !mul(target_meta_size, sizeof(CompactScalarColumn),
                     new_scalar_buffer_bytes)) {
                set_negative_keep();
                return false;
            }
        }
        if (added_cost > remaining ||
            scalar_temp_meta > remaining - added_cost ||
            needed_meta > remaining - added_cost - scalar_temp_meta) {
            set_negative_keep();
            return false;
        }
        bool failed = false;
        for (size_t row = 0; row < count; ++row) {
            auto live = table.live.find(cache.pks[row]);
            if (live == table.live.end() ||
                live->second != cache.offsets[row] ||
                table.live.size() != count) {
                invalidate_keep_negative();
                return false;
            }
            Row full = read_row_uncached(table, cache.offsets[row]);
            if (full.pk != cache.pks[row]) {
                fail("storage_error", "compact extension PK mismatch");
            }
            size_t string_cost = 0;
            for (const CompactScalarColumn &scalar : additions) {
                if (scalar.type == ColumnType::Varchar) {
                    size_t value_cost = 0;
                    if (!add(value_cost, 32) ||
                        !add(value_cost,
                             full.values[scalar.column].text.capacity()) ||
                        !add(string_cost, value_cost)) {
                        failed = true;
                        break;
                    }
                }
            }
            if (failed) break;
            if (added_cost > max_size - string_cost ||
                scalar_temp_meta > max_size - added_cost - string_cost ||
                cache.bytes + added_cost + string_cost +
                        scalar_temp_meta >
                    kCompactCacheLimitBytes) {
                failed = true;
                break;
            }
            added_cost += string_cost;
            for (CompactScalarColumn &scalar : additions) {
                const Value &value = full.values[scalar.column];
                if (scalar.type == ColumnType::BigInt) {
                    scalar.integers.push_back(value.integer);
                } else {
                    scalar.texts.push_back(value.text);
                }
            }
        }
        if (failed) {
            set_negative_keep();
            return false;
        }
        // Admit the temporary equality metadata vector and the destination
        // scalar/equality metadata growth before either vector is asked to
        // allocate.  The temporary vector is not charged to the permanent
        // compact bytes after it is freed, but it is part of the live
        // construction allowance while sidecars are built.
        const size_t old_eq_capacity = compact_cache_.equality.capacity();
        const size_t target_eq_size =
            compact_cache_.equality.size() + additions.size();
        size_t new_eq_buffer_bytes = 0;
        if (target_eq_size > old_eq_capacity) {
            if (!mul(target_eq_size, sizeof(CompactEqualityIndex),
                     new_eq_buffer_bytes)) {
                set_negative_keep();
                return false;
            }
        }
        size_t reserve_peak_headroom = 0;
        if (!add(reserve_peak_headroom, new_scalar_buffer_bytes) ||
            !add(reserve_peak_headroom, new_eq_buffer_bytes)) {
            set_negative_keep();
            return false;
        }
        size_t equality_temp_requested = 0;
        if (!mul(additions.size(), sizeof(CompactEqualityIndex),
                 equality_temp_requested)) {
            set_negative_keep();
            return false;
        }
        size_t live_temp_headroom = scalar_temp_meta;
        if (!add(live_temp_headroom, equality_temp_requested) ||
            added_cost > remaining ||
            live_temp_headroom > remaining - added_cost ||
            reserve_peak_headroom > remaining - added_cost -
                                        live_temp_headroom) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage1_extension_peak_rejects;
            mvdb_stage1_extension_peak_need =
                cache.bytes + added_cost + live_temp_headroom +
                reserve_peak_headroom;
            mvdb_stage1_extension_peak_budget = kCompactCacheLimitBytes;
#endif
            set_negative_keep();
            return false;
        }
        std::vector<CompactEqualityIndex> equality_additions;
        equality_additions.reserve(additions.size());
        size_t equality_temp_meta = 0;
        if (!mul(equality_additions.capacity(),
                 sizeof(CompactEqualityIndex), equality_temp_meta)) {
            set_negative_keep();
            return false;
        }
        live_temp_headroom = scalar_temp_meta;
        if (!add(live_temp_headroom, equality_temp_meta) ||
            added_cost > remaining ||
            live_temp_headroom > remaining - added_cost ||
            reserve_peak_headroom > remaining - added_cost -
                                        live_temp_headroom) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage1_extension_peak_rejects;
            mvdb_stage1_extension_peak_need =
                cache.bytes + added_cost + live_temp_headroom +
                reserve_peak_headroom;
            mvdb_stage1_extension_peak_budget = kCompactCacheLimitBytes;
#endif
            set_negative_keep();
            return false;
        }
        for (const CompactScalarColumn &scalar : additions) {
            if (added_cost > remaining ||
                live_temp_headroom > remaining - added_cost ||
                reserve_peak_headroom > remaining - added_cost -
                                            live_temp_headroom) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
                ++mvdb_stage1_extension_peak_rejects;
                mvdb_stage1_extension_peak_need =
                    cache.bytes + added_cost + live_temp_headroom +
                    reserve_peak_headroom;
                mvdb_stage1_extension_peak_budget = kCompactCacheLimitBytes;
#endif
                set_negative_keep();
                return false;
            }
            CompactEqualityIndex index;
            size_t index_bytes = 0;
            if (!build_equality_index(
                    scalar, count, index,
                    kCompactCacheLimitBytes - cache.bytes - added_cost -
                        live_temp_headroom - reserve_peak_headroom,
                    index_bytes)) {
                set_negative_keep();
                return false;
            }
            if (!add(added_cost, index_bytes)) {
                set_negative_keep();
                return false;
            }
            equality_additions.push_back(std::move(index));
        }
        if (added_cost > remaining ||
            live_temp_headroom > remaining - added_cost ||
            reserve_peak_headroom > remaining - added_cost -
                                        live_temp_headroom) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage1_extension_peak_rejects;
            mvdb_stage1_extension_peak_need =
                cache.bytes + added_cost + live_temp_headroom +
                reserve_peak_headroom;
            mvdb_stage1_extension_peak_budget = kCompactCacheLimitBytes;
#endif
            set_negative_keep();
            return false;
        }
        const size_t old_capacity = compact_cache_.scalars.capacity();
        bool scalar_capacity_reserved = false;
        try {
            compact_cache_.scalars.reserve(target_meta_size);
            scalar_capacity_reserved = true;
            compact_cache_.equality.reserve(target_eq_size);
        } catch (const std::bad_alloc &) {
            if (scalar_capacity_reserved) {
                // A destination capacity already grew but no row data was
                // installed; clear the entire view so no capacity is left
                // outside compact_cache_.bytes accounting.
                compact_invalidate();
                compact_record_negative(table.id, vector_column,
                                        target_scalars);
            } else {
                set_negative_keep();
            }
            return false;
        }
        const size_t new_capacity = compact_cache_.scalars.capacity();
        const size_t new_eq_capacity = compact_cache_.equality.capacity();
        size_t actual_scalar_buffer_bytes = 0;
        size_t actual_eq_buffer_bytes = 0;
        if (new_capacity > old_meta_capacity) {
            if (!mul(new_capacity, sizeof(CompactScalarColumn),
                     actual_scalar_buffer_bytes)) {
                compact_invalidate();
                compact_record_negative(table.id, vector_column,
                                        target_scalars);
                return false;
            }
        }
        if (new_eq_capacity > old_eq_capacity) {
            if (!mul(new_eq_capacity, sizeof(CompactEqualityIndex),
                     actual_eq_buffer_bytes)) {
                compact_invalidate();
                compact_record_negative(table.id, vector_column,
                                        target_scalars);
                return false;
            }
        }
        size_t reserve_peak = cache.bytes + added_cost + scalar_temp_meta +
                              equality_temp_meta;
        if (!add(reserve_peak, actual_scalar_buffer_bytes) ||
            !add(reserve_peak, actual_eq_buffer_bytes) ||
            reserve_peak > kCompactCacheLimitBytes) {
            // The vector reserve transiently held old and full new buffers.
            // Clear atomically rather than publish a view that exceeded the
            // construction allowance even if its final delta would fit.
            compact_invalidate();
            compact_record_negative(table.id, vector_column,
                                    target_scalars);
            return false;
        }
        size_t meta_growth = 0;
        size_t eq_meta_growth = 0;
        if ((new_capacity > old_capacity &&
             !mul(new_capacity - old_capacity,
                  sizeof(CompactScalarColumn), meta_growth)) ||
            (new_eq_capacity > old_eq_capacity &&
             !mul(new_eq_capacity - old_eq_capacity,
                  sizeof(CompactEqualityIndex), eq_meta_growth))) {
            compact_invalidate();
            compact_record_negative(table.id, vector_column,
                                    target_scalars);
            return false;
        }
        if (cache.bytes + added_cost + meta_growth + eq_meta_growth >
            kCompactCacheLimitBytes) {
            compact_invalidate();
            compact_record_negative(table.id, vector_column,
                                    target_scalars);
            return false;
        }
        static_assert(
            std::is_nothrow_move_constructible<CompactScalarColumn>::value,
            "compact scalar installation must not throw");
        static_assert(
            std::is_nothrow_move_constructible<CompactEqualityIndex>::value,
            "compact equality installation must not throw");
        compact_cache_.bytes += added_cost + meta_growth + eq_meta_growth;
        try {
            for (CompactScalarColumn &scalar : additions) {
                compact_cache_.scalars.push_back(std::move(scalar));
            }
            for (CompactEqualityIndex &index : equality_additions) {
                compact_cache_.equality.push_back(std::move(index));
            }
        } catch (...) {
            compact_invalidate();
            compact_record_negative(table.id, vector_column,
                                    target_scalars);
            return false;
        }
        compact_building_ = false;
        row_cache_trim_to(kRowCacheCompactLimitBytes);
        if (compact_negative_matches(table.id, vector_column,
                                     target_scalars)) {
            compact_negative_valid_ = false;
        }
        return true;
    } catch (const std::bad_alloc &) {
        set_negative_keep();
        return false;
    } catch (...) {
        compact_invalidate();
        throw;
    }
}

std::vector<OutValue> Database::compact_materialize(
    const SelectPlan &plan, const Table &table, const CompactCache &cache,
    size_t row, bool &fallback) {
    fallback = false;
    auto scalar_for = [&](uint32_t column_id) -> const CompactScalarColumn * {
        for (const CompactScalarColumn &scalar : cache.scalars) {
            if (scalar.column == column_id) return &scalar;
        }
        return nullptr;
    };
    auto compact_distance = [&](const std::vector<float> &query) -> double {
        if (query.size() != cache.vector_dim) {
            fail("dimension_mismatch", "compact distance dimension mismatch");
        }
        const float *base = &cache.vectors[row * cache.vector_dim];
        double sum = 0.0;
        for (size_t i = 0; i < cache.vector_dim; ++i) {
            double difference = static_cast<double>(base[i]) -
                                static_cast<double>(query[i]);
            sum += difference * difference;
        }
        double result = std::sqrt(sum);
        if (!std::isfinite(result)) {
            fail("value_out_of_range", "distance is not a finite number");
        }
        return result;
    };
    std::vector<OutValue> values;
    values.reserve(plan.outputs.size());
    for (const SelectPlan::Output &output : plan.outputs) {
        if (output.distance) {
            if (output.column != cache.vector_column) {
                fallback = true;
                break;
            }
            OutValue value;
            value.kind = OutValue::Kind::Double;
            value.real = compact_distance(output.query);
            values.push_back(std::move(value));
            continue;
        }
        if (output.column == table.pk_index) {
            OutValue value;
            value.kind = OutValue::Kind::Integer;
            value.integer = cache.pks[row];
            values.push_back(std::move(value));
            continue;
        }
        const ColumnDef &column = table.columns[output.column];
        if (column.type == ColumnType::Vector) {
            if (output.column != cache.vector_column) {
                fallback = true;
                break;
            }
            OutValue value;
            value.kind = OutValue::Kind::Vector;
            const float *base = &cache.vectors[row * cache.vector_dim];
            value.vector.assign(base, base + cache.vector_dim);
            values.push_back(std::move(value));
            continue;
        }
        const CompactScalarColumn *stored = scalar_for(output.column);
        if (stored == nullptr) {
            fallback = true;
            break;
        }
        OutValue value;
        if (stored->type == ColumnType::BigInt) {
            value.kind = OutValue::Kind::Integer;
            value.integer = stored->integers[row];
        } else if (stored->type == ColumnType::Varchar) {
            value.kind = OutValue::Kind::String;
            value.text = stored->texts[row];
        } else {
            fallback = true;
            break;
        }
        values.push_back(std::move(value));
    }
    if (!fallback) return values;
    Row full;
    try {
        if (!load_visible_row(table, cache.pks[row], full)) {
            fallback = true;
            return {};
        }
    } catch (...) {
        compact_invalidate();
        throw;
    }
    fallback = false;
    return evaluate_output(plan, full);
}

bool Database::compact_try_topk(const SelectPlan &plan, const Table &table,
                                size_t limit, ExecResult &result) {
    if (tx_active_ || compact_building_ || plan.order.empty()) return false;
    if (!compact_filter_supported(table, plan.condition)) return false;
    const SelectPlan::Order &order = plan.order[0];
    if (!order.from_output || order.output_index >= plan.outputs.size() ||
        !plan.outputs[order.output_index].distance) {
        return false;
    }
    const SelectPlan::Output &distance_output =
        plan.outputs[order.output_index];
    const uint32_t vector_column = distance_output.column;
    if (vector_column >= table.columns.size() ||
        table.columns[vector_column].type != ColumnType::Vector) {
        return false;
    }
    std::vector<uint32_t> required_scalars;
    for (const ResolvedCondition &condition : plan.condition) {
        if (condition.column == table.pk_index) continue;
        if (condition.column >= table.columns.size()) return false;
        const ColumnDef &column = table.columns[condition.column];
        if (column.type != ColumnType::BigInt &&
            column.type != ColumnType::Varchar) {
            return false;
        }
        required_scalars.push_back(condition.column);
    }
    std::sort(required_scalars.begin(), required_scalars.end());
    required_scalars.erase(
        std::unique(required_scalars.begin(), required_scalars.end()),
        required_scalars.end());
    auto cache_has = [&](uint32_t column_id) {
        for (const CompactScalarColumn &scalar : compact_cache_.scalars) {
            if (scalar.column == column_id) return true;
        }
        return false;
    };
    auto cache_has_required = [&]() {
        for (uint32_t column_id : required_scalars) {
            if (!cache_has(column_id)) return false;
        }
        return true;
    };
    auto negative_matches = [&](const std::vector<uint32_t> &target) {
        return compact_negative_matches(table.id, vector_column, target);
    };
    if (compact_cache_.valid &&
        compact_cache_.table_id == table.id &&
        compact_cache_.vector_column == vector_column) {
        if (!cache_has_required()) {
            std::vector<uint32_t> target = required_scalars;
            for (const CompactScalarColumn &scalar : compact_cache_.scalars) {
                target.push_back(scalar.column);
            }
            std::sort(target.begin(), target.end());
            target.erase(std::unique(target.begin(), target.end()),
                         target.end());
            if (negative_matches(target)) return false;
            std::vector<uint32_t> missing;
            for (uint32_t column_id : target) {
                if (!cache_has(column_id)) missing.push_back(column_id);
            }
            if (!compact_extend(table, missing, target)) return false;
        }
    } else {
        std::vector<uint32_t> target = required_scalars;
        if (negative_matches(target)) return false;
        if (compact_cache_.valid) {
            compact_clear_data();
            compact_negative_valid_ = false;
            compact_negative_scalar_count_ = 0;
        }
        if (!compact_build(table, vector_column, target)) return false;
    }
    const CompactCache &cache = compact_cache_;
    if (!cache.valid || cache.table_id != table.id ||
        cache.vector_column != vector_column ||
        cache.vector_dim != table.columns[vector_column].parameter ||
        cache.pks.size() != cache.offsets.size() ||
        cache.pks.size() != table.live.size() ||
        cache.vectors.size() != cache.pks.size() * cache.vector_dim) {
        compact_clear_data();
        compact_negative_valid_ = false;
        compact_negative_scalar_count_ = 0;
        return false;
    }
    for (const CompactScalarColumn &scalar : cache.scalars) {
        if ((scalar.type == ColumnType::BigInt &&
             scalar.integers.size() != cache.pks.size()) ||
            (scalar.type == ColumnType::Varchar &&
             scalar.texts.size() != cache.pks.size())) {
            compact_clear_data();
            compact_negative_valid_ = false;
            compact_negative_scalar_count_ = 0;
            return false;
        }
    }
    for (const CompactEqualityIndex &index : cache.equality) {
        bool has_scalar = false;
        for (const CompactScalarColumn &scalar : cache.scalars) {
            if (scalar.column == index.column && scalar.type == index.type) {
                has_scalar = true;
                break;
            }
        }
        const size_t groups = index.type == ColumnType::BigInt
                                  ? index.integer_keys.size()
                                  : index.text_key_rows.size();
        bool rows_valid = index.type == ColumnType::BigInt;
        if (!rows_valid) {
            rows_valid = true;
            for (uint32_t row : index.text_key_rows) {
                if (row >= cache.pks.size()) {
                    rows_valid = false;
                    break;
                }
            }
        }
        if (!has_scalar || !rows_valid || index.buckets.empty() ||
            (index.buckets.size() & (index.buckets.size() - 1)) != 0 ||
            index.group_offsets.size() != groups + 1 ||
            index.group_offsets.empty() ||
            index.group_offsets.front() != 0 ||
            index.group_offsets.back() != index.postings.size() ||
            index.postings.size() != cache.pks.size()) {
            compact_clear_data();
            compact_negative_valid_ = false;
            compact_negative_scalar_count_ = 0;
            return false;
        }
    }
    if (!cache_has_required()) return false;
    struct Winner {
        double distance = 0.0;
        int64_t pk = 0;
        size_t row = 0;
    };
    struct WinnerLess {
        bool operator()(const Winner &a, const Winner &b) const {
            if (a.distance != b.distance) return a.distance < b.distance;
            return a.pk < b.pk;
        }
    };
    if (limit == 0) {
        result.rows.clear();
        return true;
    }
    // A conjunction can start from the shortest available equality posting
    // bucket.  Every other predicate is still evaluated before distance and
    // heap admission, so ranges, contradictory equalities and Unicode
    // comparisons keep their original semantics.  An absent dictionary value
    // makes the whole AND empty without scanning rows.
    const CompactEqualityIndex *eq_index = nullptr;
    uint32_t eq_group = 0;
    size_t eq_count = 0;
    for (const ResolvedCondition &condition : plan.condition) {
        if (condition.op != CompareOp::Eq ||
            condition.column == table.pk_index ||
            condition.column >= table.columns.size()) {
            continue;
        }
        const ColumnDef &column = table.columns[condition.column];
        if (column.type != ColumnType::BigInt &&
            column.type != ColumnType::Varchar) {
            continue;
        }
        const CompactEqualityIndex *index = nullptr;
        for (const CompactEqualityIndex &candidate : cache.equality) {
            if (candidate.column == condition.column) {
                index = &candidate;
                break;
            }
        }
        if (index == nullptr) continue;
        const CompactScalarColumn *scalar = nullptr;
        for (const CompactScalarColumn &candidate : cache.scalars) {
            if (candidate.column == condition.column) {
                scalar = &candidate;
                break;
            }
        }
        if (scalar == nullptr) continue;
#ifdef MVDB_STAGE1_TEST_COUNTERS
        ++mvdb_stage1_eq_lookups;
#endif
        uint32_t group = 0;
        bool found = false;
        if (column.type == ColumnType::BigInt) {
            found = index->lookup_int(condition.literal.integer, group);
        } else {
            found = index->lookup_text(condition.literal.text, *scalar,
                                       group);
        }
        if (!found) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
            ++mvdb_stage1_eq_absent;
#endif
            result.rows.clear();
            return true;
        }
        const size_t rows = index->group_size(group);
        if (rows == 0) {
            // A present dictionary key with no posting is an internal
            // invariant failure, not an empty SQL result.  Fall back to the
            // exact scan after atomically dropping the bad view.
            compact_clear_data();
            compact_negative_valid_ = false;
            compact_negative_scalar_count_ = 0;
            return false;
        }
        if (eq_index == nullptr || rows < eq_count) {
            eq_index = index;
            eq_group = group;
            eq_count = rows;
        }
    }
    const size_t total_rows = cache.pks.size();
    const size_t candidate_rows = eq_index == nullptr ? total_rows : eq_count;
    const size_t posting_start =
        eq_index == nullptr ? 0 : eq_index->group_offsets[eq_group];
    std::priority_queue<Winner, std::vector<Winner>, WinnerLess> heap;
    // The O(1) cardinality checks above bind this built view to the current
    // table state. Every visibility mutation/lifecycle invalidates the view
    // before changing table.live, explicit transactions bypass it, and this
    // synchronous scan cannot interleave with a write. Per-row offset
    // revalidation would therefore be redundant.
    for (size_t candidate = 0; candidate < candidate_rows; ++candidate) {
#ifdef MVDB_STAGE1_TEST_COUNTERS
        ++mvdb_stage1_candidate_rows;
        if (eq_index == nullptr) ++mvdb_stage1_full_scan_rows;
#endif
        size_t row = candidate;
        if (eq_index != nullptr) {
            row = eq_index->postings[posting_start + candidate];
            if (row >= total_rows) {
                compact_clear_data();
                compact_negative_valid_ = false;
                compact_negative_scalar_count_ = 0;
                return false;
            }
        }
        bool matches = true;
        for (const ResolvedCondition &condition : plan.condition) {
            if (!compact_filter_match(table, cache, condition, row)) {
                matches = false;
                break;
            }
        }
        if (!matches) continue;
        const float *base = &cache.vectors[row * cache.vector_dim];
        double sum = 0.0;
        for (uint32_t i = 0; i < cache.vector_dim; ++i) {
            double difference = static_cast<double>(base[i]) -
                                static_cast<double>(distance_output.query[i]);
            sum += difference * difference;
        }
        double distance = std::sqrt(sum);
        if (!std::isfinite(distance)) {
            fail("value_out_of_range", "distance is not a finite number");
        }
        Winner winner;
        winner.distance = distance;
        winner.pk = cache.pks[row];
        winner.row = row;
        if (heap.size() < limit) {
            heap.push(winner);
        } else if (WinnerLess{}(winner, heap.top())) {
            heap.pop();
            heap.push(winner);
        }
    }
    std::vector<Winner> winners;
    winners.reserve(heap.size());
    while (!heap.empty()) {
        winners.push_back(heap.top());
        heap.pop();
    }
    std::sort(winners.begin(), winners.end(), WinnerLess{});
    std::vector<std::vector<OutValue>> selected;
    selected.reserve(winners.size());
    for (const Winner &winner : winners) {
        bool fallback = false;
        std::vector<OutValue> projected =
            compact_materialize(plan, table, cache, winner.row, fallback);
        if (fallback) {
            compact_clear_data();
            compact_negative_valid_ = false;
            compact_negative_scalar_count_ = 0;
            return false;
        }
        selected.push_back(std::move(projected));
    }
    result.rows = std::move(selected);
    return true;
}

namespace {

int compare_out_values(const OutValue &a, const OutValue &b) {
    auto numeric = [](const OutValue &value, double &out) {
        if (value.kind == OutValue::Kind::Integer) {
            out = static_cast<double>(value.integer);
            return true;
        }
        if (value.kind == OutValue::Kind::Float) {
            out = static_cast<double>(value.number);
            return true;
        }
        if (value.kind == OutValue::Kind::Double) {
            out = value.real;
            return true;
        }
        return false;
    };
    if (a.kind == OutValue::Kind::String || b.kind == OutValue::Kind::String) {
        if (a.kind != OutValue::Kind::String || b.kind != OutValue::Kind::String) {
            fail("type_mismatch", "cannot compare string and non-string values");
        }
        return compare_utf8(a.text, b.text);
    }
    if (a.kind == OutValue::Kind::Vector || b.kind == OutValue::Kind::Vector) {
        fail("unsupported_sql", "VECTOR values cannot be ordered");
    }
    if (a.kind == OutValue::Kind::Integer &&
        b.kind == OutValue::Kind::Integer) {
        if (a.integer < b.integer) return -1;
        if (a.integer > b.integer) return 1;
        return 0;
    }
    double av = 0.0;
    double bv = 0.0;
    if (!numeric(a, av) || !numeric(b, bv)) {
        fail("type_mismatch", "cannot compare values");
    }
    if (av < bv) return -1;
    if (av > bv) return 1;
    return 0;
}

}  // namespace

ExecResult Database::execute_select(const SelectStmt &stmt,
                                    const std::string &search_mode) {
    SelectPlan plan = build_select_plan(stmt, search_mode);
    const Table &table = *plan.table;
    ExecResult result;
    result.has_columns = true;
    result.columns = plan.columns;

    struct Candidate {
        int64_t pk = 0;
        std::vector<OutValue> out;
        std::vector<OutValue> keys;
    };
    auto compare_candidates = [&plan](const Candidate &a, const Candidate &b) {
        for (size_t i = 0; i < plan.order.size(); ++i) {
            const SelectPlan::Order &order = plan.order[i];
            const OutValue &av = order.from_output ? a.out[order.output_index]
                                                   : a.keys[i];
            const OutValue &bv = order.from_output ? b.out[order.output_index]
                                                   : b.keys[i];
            int cmp = compare_out_values(av, bv);
            if (order.descending) cmp = -cmp;
            if (cmp != 0) return cmp;
        }
        if (a.pk < b.pk) return -1;
        if (a.pk > b.pk) return 1;
        return 0;
    };
    struct Better {
        decltype(compare_candidates) *comparator;
        bool operator()(const Candidate &a, const Candidate &b) const {
            return (*comparator)(a, b) < 0;
        }
    };

    if (plan.has_limit && plan.limit == 0) return result;

    if (!plan.has_limit && plan.order.empty()) {
        for_each_visible_row(table, [&](const Row &row) {
            if (!evaluate_condition(plan.condition, row)) return true;
            result.rows.push_back(evaluate_output(plan, row));
            return true;
        });
        return result;
    }

    auto limit_to_size = [](int64_t limit) -> size_t {
        if (static_cast<uint64_t>(limit) >
            static_cast<uint64_t>(std::numeric_limits<size_t>::max())) {
            return std::numeric_limits<size_t>::max();
        }
        return static_cast<size_t>(limit);
    };
    if (plan.has_limit && plan.order.empty()) {
        const size_t limit = limit_to_size(plan.limit);
        for_each_visible_row(table, [&](const Row &row) {
            if (!evaluate_condition(plan.condition, row)) return true;
            result.rows.push_back(evaluate_output(plan, row));
            return result.rows.size() < limit;
        });
        return result;
    }

    // Narrow exact-result TopK fast path.  Both validated modes use exact
    // results, so exact and ann may share it.  The key must be one selected
    // L2_DISTANCE output ASC with LIMIT, optionally followed by the redundant
    // primary-key ASC key (selected/aliased or hidden): the latter is exactly
    // the implicit PK tie-break.  Other secondary keys, DESC, no LIMIT and all
    // other shapes keep the general fallback.
    bool exact_topk_shape =
        plan.has_limit && plan.limit > 0 &&
        (plan.order.size() == 1 || plan.order.size() == 2);
    if (exact_topk_shape) {
        const SelectPlan::Order &first = plan.order[0];
        exact_topk_shape = first.from_output && !first.descending &&
            first.output_index < plan.outputs.size() &&
            plan.outputs[first.output_index].distance;
    }
    if (exact_topk_shape && plan.order.size() == 2) {
        const SelectPlan::Order &second = plan.order[1];
        if (second.descending) {
            exact_topk_shape = false;
        } else if (second.from_output) {
            exact_topk_shape =
                second.output_index < plan.outputs.size() &&
                !plan.outputs[second.output_index].distance &&
                plan.outputs[second.output_index].column == table.pk_index;
        } else {
            exact_topk_shape = second.column == table.pk_index;
        }
    }
    if (exact_topk_shape) {
        const SelectPlan::Order &order = plan.order[0];
        const SelectPlan::Output &distance_output =
            plan.outputs[order.output_index];
        const size_t limit = limit_to_size(plan.limit);
        if (!tx_active_ &&
            compact_try_topk(plan, table, limit, result)) {
            return result;
        }
        struct TopCandidate {
            double distance = 0.0;
            int64_t pk = 0;
            std::vector<OutValue> out;
        };
        struct TopCandidateLess {
            bool operator()(const TopCandidate &a,
                            const TopCandidate &b) const {
                if (a.distance != b.distance) {
                    return a.distance < b.distance;
                }
                return a.pk < b.pk;
            }
        };
        std::priority_queue<TopCandidate, std::vector<TopCandidate>,
                            TopCandidateLess>
            heap;
        for_each_visible_row_borrowed(table, [&](const Row &row) {
            if (!evaluate_condition(plan.condition, row)) return true;
            const double distance = l2_distance(
                row.values[distance_output.column].vector,
                distance_output.query);
            if (heap.size() == limit) {
                const TopCandidate &worst = heap.top();
                if (distance > worst.distance ||
                    (distance == worst.distance && row.pk >= worst.pk)) {
                    return true;
                }
            }
            TopCandidate candidate;
            candidate.distance = distance;
            candidate.pk = row.pk;
            candidate.out = evaluate_output(plan, row);
            heap.push(std::move(candidate));
            if (heap.size() > limit) heap.pop();
            return true;
        });
        std::vector<TopCandidate> candidates;
        candidates.reserve(heap.size());
        while (!heap.empty()) {
            candidates.push_back(heap.top());
            heap.pop();
        }
        std::sort(candidates.begin(), candidates.end(),
                  TopCandidateLess{});
        result.rows.reserve(candidates.size());
        for (TopCandidate &candidate : candidates) {
            result.rows.push_back(std::move(candidate.out));
        }
        return result;
    }

    std::vector<Candidate> candidates;
    std::priority_queue<Candidate, std::vector<Candidate>, Better> heap(
        Better{&compare_candidates});
    const bool bounded = plan.has_limit;
    const size_t limit = bounded ? limit_to_size(plan.limit) : 0;
    for_each_visible_row(table, [&](const Row &row) {
        if (!evaluate_condition(plan.condition, row)) return true;
        Candidate candidate;
        candidate.pk = row.pk;
        candidate.out = evaluate_output(plan, row);
        candidate.keys.resize(plan.order.size());
        for (size_t i = 0; i < plan.order.size(); ++i) {
            const SelectPlan::Order &order = plan.order[i];
            if (order.from_output) continue;
            const Value &source = row.values[order.column];
            if (source.type == ColumnType::BigInt) {
                candidate.keys[i].kind = OutValue::Kind::Integer;
                candidate.keys[i].integer = source.integer;
            } else if (source.type == ColumnType::Varchar) {
                candidate.keys[i].kind = OutValue::Kind::String;
                candidate.keys[i].text = source.text;
            } else {
                fail("unsupported_sql", "cannot ORDER BY a VECTOR column");
            }
        }
        if (bounded) {
            heap.push(std::move(candidate));
            if (heap.size() > limit) heap.pop();
        } else {
            candidates.push_back(std::move(candidate));
        }
        return true;
    });
    if (bounded) {
        candidates.reserve(heap.size());
        while (!heap.empty()) {
            candidates.push_back(heap.top());
            heap.pop();
        }
    }
    std::sort(candidates.begin(), candidates.end(),
              [&](const Candidate &a, const Candidate &b) {
                  return compare_candidates(a, b) < 0;
              });
    result.rows.reserve(candidates.size());
    for (Candidate &candidate : candidates) {
        result.rows.push_back(std::move(candidate.out));
    }
    return result;
}

}  // namespace mvdb
