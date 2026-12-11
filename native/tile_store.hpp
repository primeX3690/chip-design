// tile_store.hpp -- out-of-core, disk-backed tile / module store + recycled scratch arenas (v12).
//
//  * TileStore   : append-only binary file of tile records (mapped netlist, ILM shell, proof certificate, ...).  Each record is written
//                  straight into a memory-mapped window of the file (zero-copy: the producer serialises into the mapping), then
//                  committed: SHA-256 of the payload, msync, posix_madvise(POSIX_MADV_DONTNEED) on the pages (Windows: FlushViewOfFile +
//                  UnmapViewOfFile; DiscardVirtualMemory is applied to the arenas) and unmap.  After commit() a tile costs ZERO resident bytes.
//                  Reads map one record read-only; release() evicts it again.  Thread-safe: space is reserved under a mutex, the payload is
//                  written outside it, so `--jobs N` workers write their tiles concurrently.
//  * ScratchArena: thread-local bump allocator that is reset (not freed) between tiles; new per-tile code (cover extraction, ILM,
//                  serialisation) allocates only from it, so after the first tile the new stages perform zero heap allocations.
//
// File layout (little endian):  [FileHeader 4096 B][record]*[index][footer]
//   record = RecHeader(64 B: magic, kind, id, size, sha256 of payload) + payload, padded to 64 B
//   index  = TileIndexEnt[n] ; footer = {magic, n, index offset}; if the footer is missing (crash) open() rescans the records.
// Implementation lives in tile_store.cpp, which api.cpp / selftest.cpp include (single translation unit build, as for the rest of native/).
#pragma once
#include <cstdint>
#include <cstring>
#include <atomic>
#include <mutex>
#include <string>
#include <unordered_map>
#include <vector>

namespace evo {

enum : uint32_t { TK_MAPPED = 1, TK_ILM = 2, TK_CERT = 3, TK_BLOB = 4 };

struct TileIndexEnt { uint64_t id, off, size; uint32_t kind, pad; uint8_t sha[32]; };     // off = payload offset in the file

// ------------------------------------------------------------------------------------------------ scratch arena
struct ScratchArena {
    struct Blk { uint8_t* p; size_t cap; };
    struct Mark { size_t cur, off; };
    std::vector<Blk> blks; size_t cur = 0, off = 0, total = 0, high = 0; uint64_t resets = 0, grows = 0, allocs = 0;
    ~ScratchArena();
    void* alloc(size_t n, size_t align = 16);
    template <class T> T* array(size_t n) { return (T*)alloc(n * sizeof(T), alignof(T) < 16 ? 16 : alignof(T)); }
    void reset();                         // O(1): recycle for the next tile (blocks stay allocated; they are reused, never re-malloc'ed)
    void trim_pages();                    // evict the pages above the used region (madvise / DiscardVirtualMemory) -> lowers the resident set
    Mark mark() const { return {cur, off}; }
    void release_to(Mark m) { cur = m.cur; off = m.off; }
    size_t used_bytes() const;
};
ScratchArena& tls_arena();                // one per worker thread, recycled across tiles

// ------------------------------------------------------------------------------------------------ the store
class TileStore {
public:
    struct Writer { uint8_t* data = nullptr; size_t size = 0; uint64_t id = 0; uint32_t kind = 0; void* map = nullptr; size_t map_len = 0; size_t map_off = 0; uint64_t file_off = 0; bool open = false; };
    struct Reader { const uint8_t* data = nullptr; size_t size = 0; void* map = nullptr; size_t map_len = 0; bool open = false; uint8_t sha[32]; };

    ~TileStore() { close(); }
    bool create(const std::string& path, std::string* err = nullptr);
    bool open_existing(const std::string& path, bool writable, std::string* err = nullptr);
    bool begin(uint32_t kind, uint64_t id, size_t size, Writer& w);               // reserve + map; fill w.data[0..size)
    bool commit(Writer& w);                                                       // hash, flush, evict, unmap, index
    bool put(uint32_t kind, uint64_t id, const void* data, size_t size);          // convenience: begin + memcpy + commit
    bool map(uint32_t kind, uint64_t id, Reader& r);                              // read-only mapping of a record's payload
    void release(Reader& r);                                                      // evict + unmap
    bool verify(uint32_t kind, uint64_t id);                                      // re-hash payload against the stored digest
    bool has(uint32_t kind, uint64_t id) const;
    bool close();
    size_t count() const { return idx_.size(); }
    uint64_t bytes() const { return end_; }
    uint64_t evictions() const { return evictions_; }
    const std::string& path() const { return path_; }
    std::vector<TileIndexEnt> index() const { std::lock_guard<std::mutex> g(mu_); return idx_; }

private:
    int fd_ = -1; void* hnd_ = nullptr; void* map_hnd_ = nullptr;                // fd (POSIX) / file + mapping handles (Windows)
    std::string path_; bool writable_ = false, closed_ = true;
    uint64_t end_ = 4096; std::atomic<uint64_t> evictions_{0}; size_t page_ = 4096;
    mutable std::mutex mu_; std::vector<TileIndexEnt> idx_;
    std::unordered_map<uint32_t, std::unordered_map<uint64_t, size_t>> latest_;
    bool unmap_evict(void* map, size_t len, bool dirty);
    bool scan_records();
    bool write_all(const void* p, size_t n, uint64_t off);
    bool read_all(void* p, size_t n, uint64_t off);
};

// resident-set helpers (current / peak, bytes; 0 when unsupported)
size_t current_rss_bytes();
size_t peak_rss_bytes();                  // whole-lifetime peak (folds windows closed by reset_peak_rss)
size_t raw_peak_rss_bytes();              // kernel high-water mark since the last reset
bool reset_peak_rss();                    // Linux: restart the VmHWM high-water mark (per-stage peak accounting); false when unsupported

}  // namespace evo
