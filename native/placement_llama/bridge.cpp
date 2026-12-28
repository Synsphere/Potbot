/* Optional CPU-only llama.cpp b12977 private worker bridge.
 * Build against the exact pinned upstream llama.h/ggml headers.
 * A C ABI keeps all library struct-by-value calls inside compiled C++.
 * No networking, subprocess launch, or filesystem output.
 */
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <llama.h>
#include <algorithm>
#include <cstdint>
#include <cstring>
#include <memory>
#include <string>
#include <vector>

#define PB_EXPORT extern "C" __declspec(dllexport)
#define PB_SYMBOL(name) decltype(&name) name##_p = nullptr
struct Api {
    HMODULE llama = nullptr, ggml = nullptr, ggml_base = nullptr;
    PB_SYMBOL(llama_backend_init);
    PB_SYMBOL(llama_backend_free);
    PB_SYMBOL(llama_model_default_params);
    PB_SYMBOL(llama_context_default_params);
    PB_SYMBOL(llama_model_load_from_file);
    PB_SYMBOL(llama_model_free);
    PB_SYMBOL(llama_init_from_model);
    PB_SYMBOL(llama_free);
    PB_SYMBOL(llama_model_get_vocab);
    PB_SYMBOL(llama_model_size);
    PB_SYMBOL(llama_model_chat_template);
    PB_SYMBOL(llama_chat_apply_template);
    PB_SYMBOL(llama_tokenize);
    PB_SYMBOL(llama_token_to_piece);
    PB_SYMBOL(llama_vocab_is_eog);
    PB_SYMBOL(llama_get_memory);
    PB_SYMBOL(llama_memory_clear);
    PB_SYMBOL(llama_n_ctx);
    PB_SYMBOL(llama_n_batch);
    PB_SYMBOL(llama_batch_get_one);
    PB_SYMBOL(llama_decode);
    PB_SYMBOL(llama_sampler_init_greedy);
    PB_SYMBOL(llama_sampler_sample);
    PB_SYMBOL(llama_sampler_free);
    PB_SYMBOL(ggml_backend_load);
    PB_SYMBOL(ggml_backend_reg_count);
    PB_SYMBOL(ggml_backend_dev_count);
    PB_SYMBOL(ggml_backend_dev_get);
    PB_SYMBOL(ggml_backend_dev_type);

    bool bind(const wchar_t *llama_path, const wchar_t *ggml_path, const wchar_t *base_path) {
        constexpr DWORD flags = LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32;
        llama = LoadLibraryExW(llama_path, nullptr, flags);
        ggml = LoadLibraryExW(ggml_path, nullptr, flags);
        ggml_base = LoadLibraryExW(base_path, nullptr, flags);
        if (!llama || !ggml || !ggml_base) return false;
#define PB_BIND(lib, name) name##_p = reinterpret_cast<decltype(name##_p)>(GetProcAddress(lib, #name)); if (!name##_p) return false
        PB_BIND(llama, llama_backend_init);
        PB_BIND(llama, llama_backend_free);
        PB_BIND(llama, llama_model_default_params);
        PB_BIND(llama, llama_context_default_params);
        PB_BIND(llama, llama_model_load_from_file);
        PB_BIND(llama, llama_model_free);
        PB_BIND(llama, llama_init_from_model);
        PB_BIND(llama, llama_free);
        PB_BIND(llama, llama_model_get_vocab);
        PB_BIND(llama, llama_model_size);
        PB_BIND(llama, llama_model_chat_template);
        PB_BIND(llama, llama_chat_apply_template);
        PB_BIND(llama, llama_tokenize);
        PB_BIND(llama, llama_token_to_piece);
        PB_BIND(llama, llama_vocab_is_eog);
        PB_BIND(llama, llama_get_memory);
        PB_BIND(llama, llama_memory_clear);
        PB_BIND(llama, llama_n_ctx);
        PB_BIND(llama, llama_n_batch);
        PB_BIND(llama, llama_batch_get_one);
        PB_BIND(llama, llama_decode);
        PB_BIND(llama, llama_sampler_init_greedy);
        PB_BIND(llama, llama_sampler_sample);
        PB_BIND(llama, llama_sampler_free);
        PB_BIND(ggml, ggml_backend_load);
        PB_BIND(ggml, ggml_backend_reg_count);
        PB_BIND(ggml, ggml_backend_dev_count);
        PB_BIND(ggml, ggml_backend_dev_get);
        PB_BIND(ggml_base, ggml_backend_dev_type);
#undef PB_BIND
        return true;
    }
    // ggml registers a process-global C++ terminate callback on DLL load.
    // Unloading it while the callback survives leaves a dangling address;
    // reloading can trip ggml's duplicate-handler assertion. This reviewed
    // child uses one exact DLL set for its lifetime; the OS releases it at
    // child exit. Do not FreeLibrary between probe/load/unload.
    ~Api() = default;
};

static Api * shared_api = nullptr;
static std::wstring shared_llama, shared_ggml, shared_base;
static bool engine_created = false;

static Api * acquire_api(const wchar_t * llama, const wchar_t * ggml, const wchar_t * base) {
    if (!llama || !ggml || !base) return nullptr;
    if (shared_api) {
        return shared_llama == llama && shared_ggml == ggml && shared_base == base
            ? shared_api : nullptr;
    }
    // A failed bind is terminal for the child; do not unload/retry a partially
    // initialized DLL set. Keep the single bridge instance process-private.
    static bool binding_attempted = false;
    if (binding_attempted) return nullptr;
    binding_attempted = true;
    auto * api = new Api;
    if (!api->bind(llama, ggml, base)) return nullptr;
    shared_llama = llama;
    shared_ggml = ggml;
    shared_base = base;
    shared_api = api;
    return shared_api;
}

struct Engine {
    Api &api;
    explicit Engine(Api &shared) : api(shared) {}
    bool initialized = false;
    llama_model *model = nullptr;
    llama_context *ctx = nullptr;
    uint32_t context = 0;
    void unload() {
        if (ctx) api.llama_free_p(ctx);
        ctx = nullptr;
        if (model) api.llama_model_free_p(model);
        model = nullptr;
    }
    ~Engine() {
        unload();
        if (initialized) api.llama_backend_free_p();
    }
};

// ABI probe resolves every symbol and calls the two struct-return defaults.
// No backend init, device discovery, model or weight loading.
PB_EXPORT int pb_probe(const wchar_t *llama, const wchar_t *ggml, const wchar_t *base) {
    auto * api = acquire_api(llama, ggml, base);
    if (!api) return 0;
    auto m = api->llama_model_default_params_p();
    auto c = api->llama_context_default_params_p();
    return !m.vocab_only && !m.no_alloc && c.n_batch > 0 && c.n_ubatch > 0 ? 1 : 0;
}

PB_EXPORT Engine *pb_create_cpu(const wchar_t *llama, const wchar_t *ggml, const wchar_t *base,
                                const char *cpu_backend) {
    try {
        auto * api = acquire_api(llama, ggml, base);
        if (!api || engine_created) return nullptr;
        engine_created = true;
        auto e = std::make_unique<Engine>(*api);
        // Exactly one explicitly selected CPU plugin, never auto-discover CUDA/RPC.
        if (!e->api.ggml_backend_load_p(cpu_backend) || e->api.ggml_backend_reg_count_p() == 0) return nullptr;
        auto n = e->api.ggml_backend_dev_count_p();
        if (n == 0) return nullptr;
        for (size_t i = 0; i < n; ++i)
            if (e->api.ggml_backend_dev_type_p(e->api.ggml_backend_dev_get_p(i))
                != GGML_BACKEND_DEVICE_TYPE_CPU) return nullptr;
        // Upstream initializes all backends if the registration list is empty.
        // The explicitly loaded CPU backend was independently verified above.
        e->api.llama_backend_init_p();
        e->initialized = true;
        return e.release();
    } catch (...) { return nullptr; }
}

PB_EXPORT uint64_t pb_load(Engine *e, const char *file, uint32_t context, int32_t threads) {
    if (!e || e->model || context < 512 || context > 32768 || threads < 1 || threads > 64)
        return 0;
    try {
        auto m = e->api.llama_model_default_params_p();
        m.n_gpu_layers = 0;
        m.check_tensors = true;
        m.vocab_only = false;
        m.no_alloc = false;
        e->model = e->api.llama_model_load_from_file_p(file, m);
        if (!e->model) return 0;
        auto c = e->api.llama_context_default_params_p();
        c.n_ctx = context;
        c.n_batch = std::min(context, uint32_t(512));
        c.n_ubatch = std::min(c.n_batch, uint32_t(128));
        c.n_seq_max = 1;
        c.n_threads = threads;
        c.n_threads_batch = threads;
        c.offload_kqv = false;
        c.op_offload = false;
        c.embeddings = false;
        e->ctx = e->api.llama_init_from_model_p(e->model, c);
        if (!e->ctx || e->api.llama_n_ctx_p(e->ctx) != context) { e->unload(); return 0; }
        e->context = context;
        return e->api.llama_model_size_p(e->model);
    } catch (...) { e->unload(); return 0; }
}

PB_EXPORT int pb_unload(Engine *e) {
    if (!e) return 0;
    e->unload();
    return 1;
}
PB_EXPORT void pb_destroy(Engine *e) { delete e; }

/* A reviewed manager-side renderer may bind a distinct raw prompt profile.
 * Both public bridge entrypoints remain private to the single child thread. */
PB_EXPORT const char * pb_model_template(Engine * e) {
    return e && e->model ? e->api.llama_model_chat_template_p(e->model, nullptr) : nullptr;
}

static int generate_prompt(Engine *e, const char *prompt, int32_t needed, bool render_special_tokens,
                                    int32_t limit, char *out, int32_t capacity,
                                    int32_t *prompt_count, int32_t *generated_count) {
    if (!e || !e->ctx || !prompt || needed <= 0 || needed > 1024*1024 ||
        limit < 1 || limit > 8192 || capacity < 1 || !out || !prompt_count ||
        !generated_count) return -1;
    try {
        auto &a=e->api;
        const auto *vocab=a.llama_model_get_vocab_p(e->model);
        if (!vocab) return -1;
        int32_t n = a.llama_tokenize_p(vocab, prompt, needed, nullptr, 0, true, true);
        if (n >= 0 || n == INT32_MIN || uint64_t(-int64_t(n)) + limit > e->context) return -1;
        std::vector<llama_token> tokens(size_t(-int64_t(n)));
        int32_t actual = a.llama_tokenize_p(vocab, prompt, needed, tokens.data(),
                                           int32_t(tokens.size()), true, true);
        if (actual != int32_t(tokens.size())) return -1;
        auto memory = a.llama_get_memory_p(e->ctx);
        if (!memory) return -1;
        a.llama_memory_clear_p(memory, true);
        uint32_t batch = a.llama_n_batch_p(e->ctx);
        if (!batch) return -1;
        for (size_t i=0; i<tokens.size(); ) {
            size_t k=std::min(size_t(batch), tokens.size()-i);
            if (a.llama_decode_p(e->ctx, a.llama_batch_get_one_p(tokens.data()+i, int32_t(k))) != 0)
                return -1;
            i += k;
        }
        auto sampler = std::unique_ptr<llama_sampler, decltype(a.llama_sampler_free_p)>(
            a.llama_sampler_init_greedy_p(), a.llama_sampler_free_p);
        if (!sampler) return -1;
        std::string result;
        *prompt_count = actual;
        *generated_count = 0;
        bool ended = false;
        for (int32_t i=0; i<limit; ++i) {
            auto t=a.llama_sampler_sample_p(sampler.get(), e->ctx, -1);
            if (a.llama_vocab_is_eog_p(vocab, t)) { ended=true; break; }
            char piece[4096];
            int32_t bytes=a.llama_token_to_piece_p(vocab, t, piece, sizeof(piece), 0, render_special_tokens);
            if (bytes<0 || size_t(bytes)+result.size()>=size_t(capacity)) return -1;
            result.append(piece, size_t(bytes));
            ++*generated_count;
            if (i+1<limit && a.llama_decode_p(e->ctx, a.llama_batch_get_one_p(&t,1)) != 0)
                return -1;
        }
        if (result.find('\0') != std::string::npos) return -1;
        std::memcpy(out, result.data(), result.size());
        out[result.size()]='\0';
        return ended ? 1 : 2;
    } catch (...) { return -1; }
}

PB_EXPORT int pb_generate_rendered(Engine *e, const char *prompt, int32_t needed,
                                    int32_t limit, char *out, int32_t capacity,
                                    int32_t *prompt_count, int32_t *generated_count) {
    // The pinned nonthinking profile must see any generated control tokens;
    // hiding them could falsely turn an invalid response into an answer.
    return generate_prompt(e,prompt,needed,true,limit,out,capacity,prompt_count,generated_count);
}

// Generic legacy candidate: simplified llama.cpp template renderer, not
// guaranteed to implement a particular model's nonthinking controls.
PB_EXPORT int pb_generate(Engine *e, const char *system, const char *user,
                           int32_t limit, char *out, int32_t capacity,
                           int32_t *prompt_count, int32_t *generated_count) {
    if (!e || !e->ctx || !system || !user) return -1;
    try {
        auto &a=e->api;
        const char *tmpl=a.llama_model_chat_template_p(e->model,nullptr);
        if (!tmpl) return -1;
        llama_chat_message messages[2]={{"system",system},{"user",user}};
        auto *start=*system?messages:messages+1;
        size_t count=*system?2:1;
        int32_t needed=a.llama_chat_apply_template_p(tmpl,start,count,true,nullptr,0);
        if (needed<=0 || needed>1024*1024) return -1;
        std::vector<char> prompt(size_t(needed)+1);
        if(a.llama_chat_apply_template_p(tmpl,start,count,true,prompt.data(),int32_t(prompt.size()))!=needed)
            return -1;
        return generate_prompt(e,prompt.data(),needed,false,limit,out,capacity,prompt_count,generated_count);
    } catch (...) { return -1; }
}
