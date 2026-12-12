// scratch2cpp runtime: Scratch 3.0 semantics on raylib.
// Emitted projects include this header; generated code provides sprite
// templates, script coroutines, and the event wiring table.
#pragma once
#include "raylib.h"
#include <algorithm>
#include <cmath>
#include <coroutine>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <map>
#include <memory>
#include <random>
#include <string>
#include <utility>
#include <vector>

namespace s2c {

// Stage geometry: Scratch stage is 480x360, origin center, y up.
constexpr double STAGE_W = 480.0, STAGE_H = 360.0;
constexpr int SCALE = 2;                       // window 960x720
constexpr int WIN_W = 960, WIN_H = 720;
inline float sx(double x) { return (float)((x + STAGE_W / 2) * SCALE); }
inline float sy(double y) { return (float)((STAGE_H / 2 - y) * SCALE); }
inline double unx(float px) { return px / SCALE - STAGE_W / 2; }
inline double uny(float py) { return STAGE_H / 2 - py / SCALE; }

// Virtual clock: real time interactively, fixed-step in --frames mode so
// headless proof runs are deterministic.
inline double g_now = 0.0;
inline bool g_headless = false;
inline bool g_stopAll = false;
inline double now() { return g_headless ? g_now : GetTime(); }
inline std::mt19937& rng() { static std::mt19937 r(12345); return r; }

// ---- Scratch value semantics ---------------------------------------------
struct Value {
    double num = 0;
    std::string str;
    bool isStr = false;
    Value() = default;
    Value(double n) : num(n) {}
    Value(int n) : num(n) {}
    Value(bool b) : num(b ? 1 : 0) {}
    Value(const char* s) : str(s), isStr(true) {}
    Value(std::string s) : str(std::move(s)), isStr(true) {}
    double toNumber() const {
        if (!isStr) return num;
        if (str.empty()) return 0;
        char* end = nullptr;
        double v = std::strtod(str.c_str(), &end);
        if (end == str.c_str()) return 0;
        while (*end == ' ' || *end == '\t') end++;
        return *end == '\0' ? v : 0;
    }
    bool isNumeric() const {
        if (!isStr) return true;
        if (str.empty()) return false;
        char* end = nullptr;
        std::strtod(str.c_str(), &end);
        while (*end == ' ' || *end == '\t') end++;
        return end != str.c_str() && *end == '\0';
    }
    std::string toString() const {
        if (isStr) return str;
        if (std::isnan(num)) return "NaN";
        if (std::isinf(num)) return num > 0 ? "Infinity" : "-Infinity";
        if (num == std::floor(num) && std::fabs(num) < 1e15)
            return std::to_string((long long)num);
        char buf[64];
        std::snprintf(buf, sizeof buf, "%.10g", num);
        return buf;
    }
    bool truthy() const {
        if (isStr) {
            std::string s;
            for (char c : str) s += (char)std::tolower((unsigned char)c);
            return !(s.empty() || s == "0" || s == "false");
        }
        return num != 0 && !std::isnan(num);
    }
};
inline bool valuesEqual(const Value& a, const Value& b) {
    if (a.isNumeric() && b.isNumeric()) return a.toNumber() == b.toNumber();
    std::string x = a.toString(), y = b.toString();
    for (auto& c : x) c = (char)std::tolower((unsigned char)c);
    for (auto& c : y) c = (char)std::tolower((unsigned char)c);
    return x == y;
}
inline int valuesCompare(const Value& a, const Value& b) {
    if (a.isNumeric() && b.isNumeric()) {
        double d = a.toNumber() - b.toNumber();
        return d < 0 ? -1 : d > 0 ? 1 : 0;
    }
    std::string x = a.toString(), y = b.toString();
    for (auto& c : x) c = (char)std::tolower((unsigned char)c);
    for (auto& c : y) c = (char)std::tolower((unsigned char)c);
    return x < y ? -1 : x > y ? 1 : 0;
}
inline double scratchMod(double a, double b) {
    if (b == 0) return std::nan("");
    double r = std::fmod(a, b);
    if (r != 0 && ((r < 0) != (b < 0))) r += b;
    return r;
}
inline Value randomValue(const Value& a, const Value& b) {
    double lo = a.toNumber(), hi = b.toNumber();
    if (lo > hi) std::swap(lo, hi);
    if (lo == std::floor(lo) && hi == std::floor(hi)) {
        std::uniform_int_distribution<long long> d((long long)lo, (long long)hi);
        return Value((double)d(rng()));
    }
    std::uniform_real_distribution<double> d(lo, hi);
    return Value(d(rng()));
}

// ---- Sprites --------------------------------------------------------------
struct Costume {
    std::string name, file;
    double cx = 0, cy = 0, bitmapResolution = 1;
    Texture2D tex{};
    bool loaded = false;
};
struct SoundAsset { std::string name, file; Sound snd{}; bool loaded = false; };

struct Sprite {
    int id = 0;
    int templ = -1;                    // index into templates
    std::string name;
    bool isStage = false, isClone = false, alive = true;
    double x = 0, y = 0, direction = 90, size = 100;
    bool visible = true;
    int costume = 0;
    std::string rotationStyle = "all around";
    double layer = 0;
    std::string sayText; bool sayThink = false; long sayToken = 0;
    double ghost = 0;                  // 0..100
    std::map<std::string, Value> vars;
    std::map<std::string, std::vector<Value>> lists;
    bool penDown = false; Color penColor = {0, 0, 255, 255}; double penSize = 1;
    double volume = 100;
};

struct Template {
    std::string name;
    bool isStage = false;
    std::vector<Costume> costumes;
    std::vector<SoundAsset> sounds;
    Sprite proto;
};

inline std::vector<Template> g_templates;
inline std::vector<std::unique_ptr<Sprite>> g_sprites;
inline std::map<std::string, Value> g_vars;
inline std::map<std::string, std::vector<Value>> g_lists;
inline int g_nextId = 1;
inline double g_timerStart = 0;
inline std::string g_answer;
inline RenderTexture2D g_penLayer;
inline bool g_penReady = false;

inline Sprite* stageSprite() {
    for (auto& s : g_sprites) if (s->isStage) return s.get();
    return nullptr;
}
inline Sprite* findSprite(const std::string& name) {
    for (auto& s : g_sprites)
        if (s->alive && !s->isClone && s->name == name) return s.get();
    return nullptr;
}
inline Costume* currentCostume(Sprite* s) {
    if (s->templ < 0) return nullptr;
    auto& cs = g_templates[s->templ].costumes;
    if (cs.empty()) return nullptr;
    int i = ((s->costume % (int)cs.size()) + (int)cs.size()) % (int)cs.size();
    return &cs[i];
}
inline void spriteRect(Sprite* s, double& w, double& h) {
    Costume* c = currentCostume(s);
    double scale = s->size / 100.0;
    if (c && c->loaded) {
        w = c->tex.width / c->bitmapResolution * scale;
        h = c->tex.height / c->bitmapResolution * scale;
    } else { w = h = 40 * scale; }
}
inline void penSegment(Sprite* s, double x0, double y0, double x1, double y1) {
    if (!g_penReady) return;
    BeginTextureMode(g_penLayer);
    DrawLineEx({sx(x0), sy(y0)}, {sx(x1), sy(y1)},
               (float)(s->penSize * SCALE), s->penColor);
    EndTextureMode();
}
inline void setPos(Sprite* s, double nx, double ny) {
    double ox = s->x, oy = s->y;
    s->x = nx; s->y = ny;
    if (s->penDown && (ox != nx || oy != ny)) penSegment(s, ox, oy, nx, ny);
}
inline void drawSpriteInto(Sprite* s, bool stamp) {
    if (!s->visible && !stamp) return;
    Costume* c = currentCostume(s);
    double scale = s->size / 100.0;
    float px = sx(s->x), py = sy(s->y);
    unsigned char alpha = (unsigned char)(255 * (1 - std::min(100.0, s->ghost) / 100.0));
    if (c && c->loaded) {
        double w = c->tex.width / c->bitmapResolution * scale;
        double h = c->tex.height / c->bitmapResolution * scale;
        Rectangle src{0, 0, (float)c->tex.width, (float)c->tex.height};
        Rectangle dst{px, py, (float)(w * SCALE), (float)(h * SCALE)};
        Vector2 origin{(float)(c->cx / c->bitmapResolution * scale * SCALE),
                       (float)(c->cy / c->bitmapResolution * scale * SCALE)};
        float rot = 0;
        if (s->rotationStyle == "all around") rot = (float)(s->direction - 90);
        else if (s->rotationStyle == "left-right" && s->direction < 0) src.width = -src.width;
        DrawTexturePro(c->tex, src, dst, origin, rot, {255, 255, 255, alpha});
    } else {
        DrawCircle((int)px, (int)py, (float)(20 * scale * SCALE), {255, 120, 40, alpha});
    }
    if (!stamp && !s->sayText.empty()) {
        int fs = 18;
        int tw = MeasureText(s->sayText.c_str(), fs);
        int bx = (int)px + 16, by = (int)py - 70;
        DrawRectangleRounded({(float)bx, (float)by, (float)tw + 20, 34}, 0.3f, 6, WHITE);
        DrawRectangleRoundedLines({(float)bx, (float)by, (float)tw + 20, 34}, 0.3f, 6, GRAY);
        DrawText(s->sayText.c_str(), bx + 10, by + 8, fs, BLACK);
    }
}
inline void stampSprite(Sprite* s) {
    if (!g_penReady) return;
    BeginTextureMode(g_penLayer);
    drawSpriteInto(s, true);
    EndTextureMode();
}
inline void clearPen() {
    if (!g_penReady) return;
    BeginTextureMode(g_penLayer);
    ClearBackground(BLANK);
    EndTextureMode();
}

// ---- Coroutine scheduler ---------------------------------------------------
struct Task {
    struct promise_type {
        std::coroutine_handle<> continuation;
        Task get_return_object() {
            return Task{std::coroutine_handle<promise_type>::from_promise(*this)};
        }
        std::suspend_always initial_suspend() noexcept { return {}; }
        struct FinalAwaiter {
            bool await_ready() noexcept { return false; }
            std::coroutine_handle<> await_suspend(
                std::coroutine_handle<promise_type> h) noexcept {
                auto cont = h.promise().continuation;
                return cont ? cont : std::noop_coroutine();
            }
            void await_resume() noexcept {}
        };
        FinalAwaiter final_suspend() noexcept { return {}; }
        void return_void() {}
        void unhandled_exception() { std::terminate(); }
    };
    std::coroutine_handle<promise_type> h;
    bool await_ready() const { return h.done(); }
    std::coroutine_handle<> await_suspend(std::coroutine_handle<> cont) {
        h.promise().continuation = cont;
        return h;
    }
    void await_resume() const {}
};
struct Job {
    std::coroutine_handle<> h;      // innermost suspended handle
    std::coroutine_handle<> top;    // script handle, for completion
    double wake = 0;
    int spriteId = -1;
    bool done = false;
};
inline std::vector<std::unique_ptr<Job>> g_jobs;
inline Job* g_current = nullptr;
inline Job* spawn(Task t, int spriteId) {
    auto j = std::make_unique<Job>();
    j->h = t.h; j->top = t.h; j->spriteId = spriteId; j->wake = now();
    Job* raw = j.get();
    g_jobs.push_back(std::move(j));
    return raw;
}
struct WaitFor {
    double seconds;
    bool await_ready() const { return seconds <= 0; }
    void await_suspend(std::coroutine_handle<> h) const {
        if (g_current) { g_current->h = h; g_current->wake = now() + seconds; }
    }
    void await_resume() const {}
};
struct NextFrame {
    bool await_ready() const { return false; }
    void await_suspend(std::coroutine_handle<> h) const {
        if (g_current) { g_current->h = h; g_current->wake = now() + 1.0 / 30.0; }
    }
    void await_resume() const {}
};
// Await spawned jobs (broadcast-and-wait) by polling each frame.
inline Task awaitJobs(std::vector<Job*> jobs) {
    while (true) {
        bool all = true;
        for (Job* j : jobs) if (!j->done) all = false;
        if (all) co_return;
        co_await NextFrame{};
    }
}
inline void runScheduler() {
    for (size_t i = 0; i < g_jobs.size(); i++) {
        Job* j = g_jobs[i].get();
        if (j->done || now() < j->wake) continue;
        g_current = j;
        j->h.resume();
        g_current = nullptr;
        if (j->top.done()) { j->done = true; j->top.destroy(); }
    }
}
inline void killSpriteJobs(int spriteId, bool keepCurrent) {
    for (auto& j : g_jobs)
        if (!j->done && j->spriteId == spriteId && !(keepCurrent && j.get() == g_current))
            j->done = true;
}

// ---- Input -----------------------------------------------------------------
inline int scratchKey(const std::string& k) {
    if (k == "space") return KEY_SPACE;
    if (k == "up arrow") return KEY_UP;
    if (k == "down arrow") return KEY_DOWN;
    if (k == "left arrow") return KEY_LEFT;
    if (k == "right arrow") return KEY_RIGHT;
    if (k == "enter") return KEY_ENTER;
    if (k.size() == 1) {
        char c = (char)std::toupper((unsigned char)k[0]);
        if (c >= 'A' && c <= 'Z') return KEY_A + (c - 'A');
        if (c >= '0' && c <= '9') return KEY_ZERO + (c - '0');
    }
    return 0;
}
inline double mouseScratchX() { return unx((float)GetMouseX()); }
inline double mouseScratchY() { return uny((float)GetMouseY()); }
inline bool touchingSprite(Sprite* a, Sprite* b) {
    if (!a || !b || !a->visible || !b->visible) return false;
    double aw, ah, bw, bh;
    spriteRect(a, aw, ah); spriteRect(b, bw, bh);
    return std::fabs(a->x - b->x) * 2 < (aw + bw) &&
           std::fabs(a->y - b->y) * 2 < (ah + bh);
}
inline Color parseColor(const std::string& hex) {
    if (hex.size() == 7 && hex[0] == '#') {
        auto v = [&](int i) { return (unsigned char)std::stoi(hex.substr(i, 2), nullptr, 16); };
        return {v(1), v(3), v(5), 255};
    }
    return {0, 0, 255, 255};
}
inline std::string lower(std::string s) {
    for (auto& c : s) c = (char)std::tolower((unsigned char)c);
    return s;
}
inline double mathOp(const std::string& op, double v) {
    const double D = 3.141592653589793 / 180.0;
    if (op == "abs") return std::fabs(v);
    if (op == "floor") return std::floor(v);
    if (op == "ceiling") return std::ceil(v);
    if (op == "sqrt") return std::sqrt(v);
    if (op == "sin") return std::sin(v * D);
    if (op == "cos") return std::cos(v * D);
    if (op == "tan") return std::tan(v * D);
    if (op == "asin") return std::asin(v) / D;
    if (op == "acos") return std::acos(v) / D;
    if (op == "atan") return std::atan(v) / D;
    if (op == "ln") return std::log(v);
    if (op == "log") return std::log10(v);
    if (op == "e ^") return std::exp(v);
    if (op == "10 ^") return std::pow(10, v);
    return v;
}
} // namespace s2c
