// tile_store.cpp -- implementation (included by api.cpp / selftest.cpp; every function is `inline`, so a stand-alone compile is also safe).
#include "tile_store.hpp"
#include "sha256.hpp"
#include <atomic>
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#ifdef _WIN32
#  define WIN32_LEAN_AND_MEAN
#  include <windows.h>
#  include <psapi.h>
#else
#  include <fcntl.h>
#  include <sys/mman.h>
#  include <sys/resource.h>
#  include <sys/stat.h>
#  include <unistd.h>
#endif

namespace evo {

static const uint64_t FILE_MAGIC = 0x314C4954304F5645ull;   // "EVO0TIL1"
static const uint32_t REC_MAGIC = 0x52434554u;               // "TECR"
static const uint64_t FOOT_MAGIC = 0x58444954304F5645ull;    // "EVO0TIDX"
struct RecHeader { uint32_t magic, kind; uint64_t id, size; uint8_t sha[32]; uint64_t pad; };       // 64 bytes
struct Footer { uint64_t magic, n, index_off, end; };
static_assert(sizeof(RecHeader) == 64, "record header must be 64 bytes");

// ------------------------------------------------------------------------------------------------ resident set helpers
inline size_t current_rss_bytes() {
#ifdef _WIN32
    PROCESS_MEMORY_COUNTERS pmc; if (GetProcessMemoryInfo(GetCurrentProcess(), &pmc, sizeof pmc)) return (size_t)pmc.WorkingSetSize; return 0;
#elif defined(__linux__)
    FILE* f = std::fopen("/proc/self/statm", "r"); if (!f) return 0;
    long a = 0, b = 0; int n = std::fscanf(f, "%ld %ld", &a, &b); std::fclose(f);
    return n == 2 ? (size_t)b * (size_t)sysconf(_SC_PAGESIZE) : 0;
#else
    return 0;
#endif
}
static std::atomic<size_t>& folded_peak() { static std::atomic<size_t> p(0); return p; }     // running max over every reset_peak_rss() window
inline size_t raw_peak_rss_bytes() {
#ifdef _WIN32
    PROCESS_MEMORY_COUNTERS pmc; if (GetProcessMemoryInfo(GetCurrentProcess(), &pmc, sizeof pmc)) return (size_t)pmc.PeakWorkingSetSize; return 0;
#elif defined(__linux__)
    FILE* f = std::fopen("/proc/self/status", "r"); if (!f) return 0;
    char line[256]; size_t kb = 0;
    while (std::fgets(line, sizeof line, f)) if (!std::strncmp(line, "VmHWM:", 6)) { kb = (size_t)std::strtoull(line + 6, nullptr, 10); break; }
    std::fclose(f); return kb * 1024;
#else
    struct rusage ru; if (getrusage(RUSAGE_SELF, &ru) == 0) return (size_t)ru.ru_maxrss * 1024; return 0;
#endif
}
// Peak resident set of the whole process lifetime: the kernel's VmHWM may have been reset for per-stage accounting, so the windows are folded in.
inline size_t peak_rss_bytes() { size_t a = raw_peak_rss_bytes(), b = folded_peak().load(); return a > b ? a : b; }
inline bool reset_peak_rss() {
#if defined(__linux__)
    { size_t cur = raw_peak_rss_bytes(), prev = folded_peak().load(); while (cur > prev && !folded_peak().compare_exchange_weak(prev, cur)) {} }     // fold the window being closed
    FILE* f = std::fopen("/proc/self/clear_refs", "w"); if (!f) return false; bool ok = std::fputs("5", f) >= 0; std::fclose(f); return ok;
#else
    return false;
#endif
}

// ------------------------------------------------------------------------------------------------ platform page eviction
static inline size_t page_size() {
#ifdef _WIN32
    SYSTEM_INFO si; GetSystemInfo(&si); return (size_t)si.dwAllocationGranularity;
#else
    long p = sysconf(_SC_PAGESIZE); return p > 0 ? (size_t)p : 4096;
#endif
}
// Drop the resident pages of [p, p+len).  glibc implements posix_madvise(POSIX_MADV_DONTNEED) as a no-op, so on Linux the real
// madvise(MADV_DONTNEED) is issued as well (safe for file-backed shared mappings after msync: the data lives in the file).
static inline void evict_range(void* p, size_t len) {
    if (!p || !len) return;
#ifdef _WIN32
    VirtualAlloc(p, len, MEM_RESET, PAGE_READWRITE);
#else
    posix_madvise(p, len, POSIX_MADV_DONTNEED);
#  ifdef __linux__
    madvise(p, len, MADV_DONTNEED);
#  endif
#endif
}

// ------------------------------------------------------------------------------------------------ scratch arena
inline ScratchArena::~ScratchArena() {
    for (Blk& b : blks) {
#ifdef _WIN32
        VirtualFree(b.p, 0, MEM_RELEASE);
#else
        munmap(b.p, b.cap);
#endif
    }
}
inline size_t ScratchArena::used_bytes() const { size_t u = 0; for (size_t i = 0; i < cur && i < blks.size(); i++) u += blks[i].cap; return u + off; }
inline void* ScratchArena::alloc(size_t n, size_t align) {
    allocs++;
    if (n == 0) n = 1;
    for (;;) {
        if (cur < blks.size()) {
            size_t a = (off + align - 1) & ~(align - 1);
            if (a + n <= blks[cur].cap) { void* r = blks[cur].p + a; off = a + n; size_t u = used_bytes(); if (u > high) high = u; return r; }
            cur++; off = 0; continue;
        }
        size_t cap = std::max<size_t>(n + align, blks.empty() ? ((size_t)8 << 20) : blks.back().cap * 2);
        cap = (cap + 65535) & ~(size_t)65535;
#ifdef _WIN32
        void* p = VirtualAlloc(nullptr, cap, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE); if (!p) throw std::bad_alloc();
#else
        void* p = mmap(nullptr, cap, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0); if (p == MAP_FAILED) throw std::bad_alloc();
#endif
        blks.push_back({(uint8_t*)p, cap}); total += cap; grows++;
        off = 0;
    }
}
inline void ScratchArena::reset() { cur = 0; off = 0; resets++; }
inline void ScratchArena::trim_pages() {
    size_t ps = page_size();
    for (size_t i = 0; i < blks.size(); i++) {
        size_t from = i < cur ? blks[i].cap : (i == cur ? ((off + ps - 1) & ~(ps - 1)) : 0);
        if (i > cur || (i == cur && from < blks[i].cap)) evict_range(blks[i].p + (i > cur ? 0 : from), blks[i].cap - (i > cur ? 0 : from));
    }
}
inline ScratchArena& tls_arena() { thread_local ScratchArena a; return a; }

// ------------------------------------------------------------------------------------------------ store: file primitives
inline bool TileStore::write_all(const void* p, size_t n, uint64_t off) {
#ifdef _WIN32
    OVERLAPPED ov{}; ov.Offset = (DWORD)(off & 0xffffffffu); ov.OffsetHigh = (DWORD)(off >> 32); DWORD w = 0;
    return WriteFile((HANDLE)hnd_, p, (DWORD)n, &w, &ov) && w == n;
#else
    const uint8_t* q = (const uint8_t*)p;
    while (n) { ssize_t w = pwrite(fd_, q, n, (off_t)off); if (w < 0) { if (errno == EINTR) continue; return false; } q += w; n -= (size_t)w; off += (uint64_t)w; }
    return true;
#endif
}
inline bool TileStore::read_all(void* p, size_t n, uint64_t off) {
#ifdef _WIN32
    OVERLAPPED ov{}; ov.Offset = (DWORD)(off & 0xffffffffu); ov.OffsetHigh = (DWORD)(off >> 32); DWORD r = 0;
    return ReadFile((HANDLE)hnd_, p, (DWORD)n, &r, &ov) && r == n;
#else
    uint8_t* q = (uint8_t*)p;
    while (n) { ssize_t r = pread(fd_, q, n, (off_t)off); if (r <= 0) { if (r < 0 && errno == EINTR) continue; return false; } q += r; n -= (size_t)r; off += (uint64_t)r; }
    return true;
#endif
}
inline bool TileStore::create(const std::string& path, std::string* err) {
    path_ = path; page_ = page_size(); writable_ = true; closed_ = false; idx_.clear(); latest_.clear(); end_ = 4096; evictions_ = 0;
#ifdef _WIN32
    HANDLE h = CreateFileA(path.c_str(), GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ, nullptr, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) { if (err) *err = "CreateFile failed"; closed_ = true; return false; }
    hnd_ = h;
#else
    fd_ = ::open(path.c_str(), O_RDWR | O_CREAT | O_TRUNC, 0644);
    if (fd_ < 0) { if (err) *err = std::string("open: ") + std::strerror(errno); closed_ = true; return false; }
#endif
    uint8_t hdr[4096]; std::memset(hdr, 0, sizeof hdr); std::memcpy(hdr, &FILE_MAGIC, 8); uint32_t ver = 1; std::memcpy(hdr + 8, &ver, 4);
    return write_all(hdr, sizeof hdr, 0);
}
inline bool TileStore::open_existing(const std::string& path, bool writable, std::string* err) {
    path_ = path; page_ = page_size(); writable_ = writable; closed_ = false; idx_.clear(); latest_.clear(); evictions_ = 0;
#ifdef _WIN32
    HANDLE h = CreateFileA(path.c_str(), writable ? (GENERIC_READ | GENERIC_WRITE) : GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) { if (err) *err = "CreateFile failed"; closed_ = true; return false; }
    hnd_ = h; LARGE_INTEGER sz; GetFileSizeEx(h, &sz); uint64_t fsz = (uint64_t)sz.QuadPart;
#else
    fd_ = ::open(path.c_str(), writable ? O_RDWR : O_RDONLY);
    if (fd_ < 0) { if (err) *err = std::string("open: ") + std::strerror(errno); closed_ = true; return false; }
    struct stat st; if (fstat(fd_, &st) != 0) { ::close(fd_); fd_ = -1; closed_ = true; return false; } uint64_t fsz = (uint64_t)st.st_size;
#endif
    uint64_t magic = 0; if (fsz < 4096 || !read_all(&magic, 8, 0) || magic != FILE_MAGIC) { if (err) *err = "not an EvoHDL tile store"; writable_ = false; close(); return false; }
    Footer ft{}; bool ok = false;
    if (fsz >= 4096 + sizeof ft && read_all(&ft, sizeof ft, fsz - sizeof ft) && ft.magic == FOOT_MAGIC && ft.index_off + ft.n * sizeof(TileIndexEnt) + sizeof ft <= fsz) {
        idx_.resize((size_t)ft.n); ok = ft.n == 0 || read_all(idx_.data(), (size_t)ft.n * sizeof(TileIndexEnt), ft.index_off); end_ = ft.end;
    }
    if (!ok) { idx_.clear(); end_ = fsz; if (!scan_records()) { if (err) *err = "corrupt store"; close(); return false; } }
    for (size_t i = 0; i < idx_.size(); ++i) latest_[idx_[i].kind][idx_[i].id] = i;
    return true;
}
inline bool TileStore::scan_records() {      // crash recovery: walk the record headers
    uint64_t fsz;
#ifdef _WIN32
    LARGE_INTEGER sz; GetFileSizeEx((HANDLE)hnd_, &sz); fsz = (uint64_t)sz.QuadPart;
#else
    struct stat st; if (fstat(fd_, &st) != 0) return false; fsz = (uint64_t)st.st_size;
#endif
    uint64_t pos = 4096;
    while (pos + sizeof(RecHeader) <= fsz) {
        RecHeader rh; if (!read_all(&rh, sizeof rh, pos) || rh.magic != REC_MAGIC) break;
        if (pos + sizeof rh + rh.size > fsz) break;
        TileIndexEnt e{}; e.id = rh.id; e.off = pos + sizeof rh; e.size = rh.size; e.kind = rh.kind; std::memcpy(e.sha, rh.sha, 32); idx_.push_back(e);
        pos += sizeof rh + ((rh.size + 63) & ~(uint64_t)63);
    }
    end_ = pos; return true;
}
inline bool TileStore::unmap_evict(void* map, size_t len, bool dirty) {
    if (!map) return true;
#ifdef _WIN32
    bool ok = !dirty || FlushViewOfFile(map, len);
    evictions_++;
    return UnmapViewOfFile(map) && ok;
#else
    bool ok = !dirty || msync(map, len, MS_SYNC) == 0;
    evict_range(map, len);
    evictions_++;
    return munmap(map, len) == 0 && ok;
#endif
}
inline bool TileStore::begin(uint32_t kind, uint64_t id, size_t size, Writer& w) {
    if (!writable_ || closed_) return false;
    uint64_t rec_off, rec_end;
    {
        std::lock_guard<std::mutex> g(mu_);
        rec_off = end_; rec_end = rec_off + sizeof(RecHeader) + ((size + 63) & ~(size_t)63); end_ = rec_end;
#ifdef _WIN32
        LARGE_INTEGER li; li.QuadPart = (LONGLONG)rec_end; SetFilePointerEx((HANDLE)hnd_, li, nullptr, FILE_BEGIN); SetEndOfFile((HANDLE)hnd_);
#else
        if (ftruncate(fd_, (off_t)rec_end) != 0) { end_ = rec_off; return false; }
#endif
    }
    uint64_t aligned = rec_off & ~(uint64_t)(page_ - 1); size_t delta = (size_t)(rec_off - aligned), len = delta + sizeof(RecHeader) + size;
#ifdef _WIN32
    HANDLE mh = CreateFileMappingA((HANDLE)hnd_, nullptr, PAGE_READWRITE, (DWORD)(rec_end >> 32), (DWORD)(rec_end & 0xffffffffu), nullptr);
    if (!mh) return false;
    void* m = MapViewOfFile(mh, FILE_MAP_WRITE, (DWORD)(aligned >> 32), (DWORD)(aligned & 0xffffffffu), len); CloseHandle(mh);
    if (!m) return false;
#else
    void* m = mmap(nullptr, len, PROT_READ | PROT_WRITE, MAP_SHARED, fd_, (off_t)aligned);
    if (m == MAP_FAILED) return false;
#endif
    w.map = m; w.map_len = len; w.map_off = delta; w.file_off = rec_off; w.size = size; w.id = id; w.kind = kind; w.open = true;
    w.data = (uint8_t*)m + delta + sizeof(RecHeader);
    return true;
}
inline bool TileStore::commit(Writer& w) {
    if (!w.open) return false;
    RecHeader rh{}; rh.magic = REC_MAGIC; rh.kind = w.kind; rh.id = w.id; rh.size = w.size; Sha256::of(w.data, w.size, rh.sha);
    std::memcpy((uint8_t*)w.map + w.map_off, &rh, sizeof rh);
    TileIndexEnt e{}; e.id = w.id; e.off = w.file_off + sizeof rh; e.size = w.size; e.kind = w.kind; std::memcpy(e.sha, rh.sha, 32);
    bool ok = unmap_evict(w.map, w.map_len, true);
    if (ok) { std::lock_guard<std::mutex> g(mu_); latest_[e.kind][e.id] = idx_.size(); idx_.push_back(e); }
    w.open = false; w.map = nullptr; w.data = nullptr;
    return ok;
}
inline bool TileStore::put(uint32_t kind, uint64_t id, const void* data, size_t size) {
    Writer w; if (!begin(kind, id, size, w)) return false; if (size) std::memcpy(w.data, data, size); return commit(w);
}
inline bool TileStore::has(uint32_t kind, uint64_t id) const {
    std::lock_guard<std::mutex> g(mu_);
    auto records = latest_.find(kind);
    return records != latest_.end() && records->second.count(id);
}
inline bool TileStore::map(uint32_t kind, uint64_t id, Reader& r) {
    TileIndexEnt e{};
    {
        std::lock_guard<std::mutex> g(mu_);
        auto records = latest_.find(kind); if (records == latest_.end()) return false;
        auto it = records->second.find(id); if (it == records->second.end()) return false;
        e = idx_[it->second];
    }
    uint64_t aligned = e.off & ~(uint64_t)(page_ - 1); size_t delta = (size_t)(e.off - aligned), len = delta + (size_t)e.size;
    if (e.size == 0) { r.data = nullptr; r.size = 0; r.open = true; r.map = nullptr; std::memcpy(r.sha, e.sha, 32); return true; }
#ifdef _WIN32
    HANDLE mh = CreateFileMappingA((HANDLE)hnd_, nullptr, PAGE_READONLY, 0, 0, nullptr); if (!mh) return false;
    void* m = MapViewOfFile(mh, FILE_MAP_READ, (DWORD)(aligned >> 32), (DWORD)(aligned & 0xffffffffu), len); CloseHandle(mh); if (!m) return false;
#else
    void* m = mmap(nullptr, len, PROT_READ, MAP_SHARED, fd_, (off_t)aligned); if (m == MAP_FAILED) return false;
#endif
    r.map = m; r.map_len = len; r.data = (const uint8_t*)m + delta; r.size = (size_t)e.size; r.open = true; std::memcpy(r.sha, e.sha, 32);
    return true;
}
inline void TileStore::release(Reader& r) { if (!r.open) return; unmap_evict(r.map, r.map_len, false); r.open = false; r.map = nullptr; r.data = nullptr; }
inline bool TileStore::verify(uint32_t kind, uint64_t id) {
    Reader r; if (!map(kind, id, r)) return false;
    uint8_t d[32]; Sha256::of(r.data, r.size, d); bool ok = std::memcmp(d, r.sha, 32) == 0; release(r); return ok;
}
inline bool TileStore::close() {
    if (closed_) return true;
    bool ok = true;
    if (writable_) {
        std::lock_guard<std::mutex> g(mu_);
        Footer ft{FOOT_MAGIC, (uint64_t)idx_.size(), end_, 0};
        if (!idx_.empty()) ok = write_all(idx_.data(), idx_.size() * sizeof(TileIndexEnt), end_);
        uint64_t foot_off = end_ + idx_.size() * sizeof(TileIndexEnt); ft.end = end_;
        ok = ok && write_all(&ft, sizeof ft, foot_off);
    }
#ifdef _WIN32
    if (hnd_) CloseHandle((HANDLE)hnd_); hnd_ = nullptr;
#else
    if (fd_ >= 0) { if (writable_ && fsync(fd_) != 0) ok = false; ::close(fd_); fd_ = -1; }
#endif
    closed_ = true; return ok;
}

}  // namespace evo
