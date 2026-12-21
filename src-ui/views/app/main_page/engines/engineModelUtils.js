export const TRANSCRIPTION_ENGINE_OPTIONS = [
    "Whisper",
    "Whisper Thai",
    "Whisper Cloud",
    "Google",
    "Bing",
    "Vosk",
    "Parakeet",
    "SenseVoice",
];

export const WHISPER_CLOUD_MODELS = [
    "whisper-large-v3",
    "whisper-large-v3-turbo",
];

// Approximate VRAM in GB with the "auto" compute type. tiny, small,
// thai-thonburian-small, large-v3-turbo-int8 and thai-mort666-large-v3-fp16
// were measured on an RTX 3070 Ti; the others share an architecture with one
// of those. Models without a comparable measurement are left out.
export const WHISPER_GPU_MEMORY_GB = {
    "tiny": 0.2,
    "small": 0.4,
    "large-v1": 2,
    "large-v2": 2,
    "large-v3": 2,
    "large-v3-turbo-int8": 1.1,
    "large-v3-turbo": 1.1,
    "thai-thonburian-small": 0.4,
    "thai-thonburian-large-v2": 2,
    "thai-thonburian-large-v3-int8": 2,
    "thai-mort666-large-v3-fp16": 2,
    "breeze-asr-25-int8": 2,
    "chinese-belle-large-v3-turbo-int8": 1.1,
    "chinese-belle-large-v3-punct-int8": 2,
    "chinese-taiwan-small": 0.4,
    "chinese-breeze-asr-26-taigi-int8": 2,
    "chinese-cantonese-small": 0.4,
    "chinese-cantonese-large-v3-turbo": 1.1,
};

export const WHISPER_PRESETS = [
    {
        id: "fast",
        candidates: ["tiny"],
        decodingProfile: "fast",
    },
    {
        id: "balanced",
        candidates: ["small"],
        decodingProfile: "balanced",
    },
    {
        id: "better",
        candidates: ["large-v3-turbo-int8"],
        decodingProfile: "accurate",
    },
    {
        id: "accurate",
        candidates: ["large-v3-turbo"],
        decodingProfile: "accurate",
    },
    {
        id: "best_accuracy",
        candidates: ["large-v3"],
        decodingProfile: "accurate",
    },
];

export const WHISPER_THAI_PRESETS = [
    {
        id: "fast",
        candidates: ["thai-thonburian-small"],
        decodingProfile: "fast",
    },
    {
        id: "balanced",
        candidates: ["thai-thonburian-large-v3-int8"],
        decodingProfile: "balanced",
    },
    {
        id: "best_accuracy",
        candidates: ["thai-mort666-large-v3-fp16"],
        decodingProfile: "accurate",
    },
];

export const WHISPER_CHINESE_PRESETS = [
    {
        id: "fast",
        candidates: ["chinese-belle-large-v3-turbo-int8"],
        decodingProfile: "fast",
    },
    {
        id: "balanced",
        candidates: ["breeze-asr-25-int8"],
        decodingProfile: "balanced",
    },
    {
        id: "best_accuracy",
        candidates: ["chinese-belle-large-v3-punct-int8"],
        decodingProfile: "accurate",
    },
];

export const isChineseTunedModel = (modelId = "") => (
    modelId === "breeze-asr-25-int8" || String(modelId).startsWith("chinese-")
);

export const getTunedLanguageFamily = (modelId) => (
    isChineseTunedModel(modelId) ? "chinese" : "thai"
);

// Whisper Tuning (engine id "Whisper Thai") limits recognition languages to
// the language of the profile's tuned model; other engines return null.
export const getTunedLanguageLock = (engine, profile) => (
    engine === "Whisper Thai"
        ? getTunedLanguageFamily(profile?.models?.["Whisper Thai"])
        : null
);

export const CLOUD_RECOMMENDATIONS = [
    {
        id: "google",
        engine: "Google",
        tier: "cloud",
        profile: "cloud",
        titleKey: "cloud_google_title",
        detailKey: "cloud_google_detail",
        modelLabelKey: "cloud_service",
        statusKey: "cloud_available",
    },
    {
        id: "bing",
        engine: "Bing",
        tier: "cloud",
        profile: "cloud",
        titleKey: "cloud_bing_title",
        detailKey: "cloud_bing_detail",
        modelLabelKey: "cloud_service",
        statusKey: "cloud_available",
    },
    {
        id: "whisper-cloud",
        engine: "Whisper Cloud",
        tier: "cloud",
        profile: "cloud",
        titleKey: "cloud_whisper_title",
        detailKey: "cloud_whisper_detail",
        modelLabelKey: "cloud_service",
        statusKey: "cloud_available",
    },
];

export const CPU_RECOMMENDATIONS = [
    {
        id: "vosk",
        engine: "Vosk",
        tier: "cpu",
        profile: "cpu",
        titleKey: "vosk_title",
        detailKey: "vosk_detail",
        languageSpecific: true,
        modelLabelKey: "language_specific_model",
        statusKey: "select_language_model",
    },
    {
        id: "sensevoice",
        engine: "SenseVoice",
        modelId: "sensevoice-small-int8",
        tier: "cpu",
        profile: "int8",
        titleKey: "sensevoice_title",
        detailKey: "sensevoice_detail",
    },
];

const installedModelIds = (statuses) => new Set(
    (Array.isArray(statuses) ? statuses : [])
        .filter((status) => status?.is_downloaded === true)
        .map((status) => status.id),
);

export const findPresetCandidate = ({ presetId, statuses, installedOnly = false, presets = WHISPER_PRESETS }) => {
    const preset = presets.find((item) => item.id === presetId);
    if (!preset) return null;

    const statusById = new Map(
        (Array.isArray(statuses) ? statuses : []).map((status) => [status.id, status]),
    );
    const installed = installedModelIds(statuses);
    const candidate = preset.candidates.find((id) => (
        statusById.has(id) && (!installedOnly || installed.has(id))
    ));
    return candidate ? statusById.get(candidate) : null;
};

export const resolveWhisperRecommendation = ({ statuses, selectedDevice }) => {
    const installed = installedModelIds(statuses);
    const isCuda = selectedDevice?.device === "cuda";
    // Do not automatically switch a CPU-only session to a large model just
    // because it happens to be installed. It remains available under
    // Advanced models for an explicit user choice.
    const priority = isCuda
        ? ["best_accuracy", "accurate", "better", "balanced", "fast"]
        : ["balanced", "fast"];

    for (const presetId of priority) {
        const preset = WHISPER_PRESETS.find((item) => item.id === presetId);
        const modelId = preset?.candidates.find((id) => installed.has(id));
        if (modelId) {
            return {
                presetId,
                modelId,
                reason: isCuda ? "cuda" : "cpu",
            };
        }
    }

    return { presetId: null, modelId: null, reason: "no_installed_model" };
};

export const getPresetForModel = (modelId) => (
    WHISPER_PRESETS.find((preset) => preset.candidates.includes(modelId))?.id ?? null
);

export const MODEL_FILTER_CATEGORIES = [
    { id: "all", labelKey: "main_page.models_hub.filter_all", fallback: "All Models" },
    { id: "cpu", labelKey: "main_page.models_hub.filter_cpu", fallback: "CPU Friendly" },
    { id: "gpu", labelKey: "main_page.models_hub.filter_gpu", fallback: "GPU Accelerated" },
    { id: "cloud", labelKey: "main_page.models_hub.filter_cloud", fallback: "Cloud" },
    { id: "thai", labelKey: "main_page.models_hub.filter_thai", fallback: "Thai Specialist" },
    { id: "chinese", labelKey: "main_page.models_hub.filter_chinese", fallback: "Chinese Specialist" },
];

export const getModelsHubCopyKey = (key) => (
    typeof key === "string" && key.startsWith("main_page.models_hub.")
        ? key
        : `main_page.models_hub.${key ?? ""}`
);

export const MODEL_RATING_MAX = 5;

// Relative [speed, accuracy] on a 1-5 scale. Model size sets the base
// (tiny > small > medium/turbo > large for speed, the reverse for accuracy);
// within a family the preset order (fast < balanced < best) breaks ties,
// e.g. FP16 or accurate-decoding presets rank slower and more accurate.
// These are rankings for picking a model, not benchmark results.
const WHISPER_MODEL_RATINGS = {
    "tiny": [5, 1],
    "base": [5, 1],
    "small": [4, 2],
    "medium": [3, 3],
    "large-v3-turbo-int8": [4, 3],
    "large-v3-turbo": [3, 4],
    "large-v1": [2, 3],
    "large-v2": [2, 4],
    "large-v3": [2, 5],
    "thai-thonburian-small": [4, 2],
    "thai-thonburian-medium": [3, 3],
    "thai-thonburian-distilled-large-v3": [3, 3],
    "thai-thonburian-large-v2": [2, 4],
    "thai-thonburian-large-v3-int8": [2, 4],
    "thai-mort666-large-v3-fp16": [1, 5],
    "chinese-taiwan-small": [4, 2],
    "chinese-cantonese-small": [4, 2],
    "chinese-belle-large-v3-turbo-int8": [4, 3],
    "chinese-cantonese-large-v3-turbo": [3, 3],
    "breeze-asr-25-int8": [2, 4],
    "chinese-breeze-asr-26-taigi-int8": [2, 4],
    "chinese-belle-large-v3-punct-int8": [1, 5],
};

export const getModelRatings = (engine, modelId = "") => {
    const id = (modelId || "").toLowerCase();
    const eng = (engine || "").toLowerCase();
    const rate = ([speed, quality]) => ({ speed, quality });

    if (WHISPER_MODEL_RATINGS[id]) return rate(WHISPER_MODEL_RATINGS[id]);
    if (eng === "whisper cloud" || id.startsWith("whisper-large")) {
        return rate(id.includes("turbo") ? [5, 4] : [4, 5]);
    }
    if (eng === "google" || eng === "bing" || eng.includes("cloud") || id.includes("cloud")) return rate([4, 3]);
    if (eng.includes("vosk") || id.includes("vosk")) return rate(id.includes("large") ? [3, 3] : [5, 2]);
    if (eng.includes("sensevoice") || id.includes("sensevoice")) return rate(id.includes("fp32") ? [4, 3] : [5, 3]);
    if (id.includes("600m") || id.includes("0.6b")) return rate([3, 3]);
    if (id.includes("tiny") || id.includes("base")) return rate([5, 1]);
    if (id.includes("small")) return rate([4, 2]);
    if (id.includes("medium") || id.includes("turbo") || id.includes("distil")) return rate([3, 3]);
    return rate([2, 4]);
};

export const getModelSuitability = (engine, modelId = "") => ({
    ...getModelBadge(engine, modelId),
    ...getModelRatings(engine, modelId),
});

const getModelBadge = (engine, modelId = "") => {
    const id = (modelId || "").toLowerCase();
    const eng = (engine || "").toLowerCase();

    if (eng.includes("cloud") || eng === "google" || eng === "bing" || id.includes("cloud")) {
        return {
            tier: "cloud",
            badge: "Zero PC Load",
            summary: "Groq-hosted Cloud AI · 0% CPU/VRAM usage",
        };
    }

    if (isChineseTunedModel(id)) {
        return {
            tier: "chinese",
            badge: "Chinese Specialist",
            summary: "Whisper fine-tuned for Mandarin, Taiwanese or Cantonese",
        };
    }

    if (eng.includes("thai") || id.includes("thai")) {
        return {
            tier: "thai",
            badge: "Thai Specialist",
            summary: "BioDataLab Thonburian fine-tuned for Thai",
        };
    }

    if (eng.includes("vosk") || eng.includes("sensevoice") || id.includes("vosk") || id.includes("sensevoice")) {
        return {
            tier: "cpu",
            badge: "CPU Friendly",
            summary: "Low-resource local recognition for CPU runtimes",
        };
    }

    if (id.includes("tiny") || id.includes("base") || id.includes("small-") || id === "sensevoice-small-int8") {
        return {
            tier: "cpu",
            badge: "CPU Friendly",
            summary: "Ultra-fast response · Lightweight memory footprint",
        };
    }

    if (id.includes("small") || id.includes("600m")) {
        return {
            tier: "cpu",
            badge: "CPU / GPU Balanced",
            summary: "Great balance of accuracy and speech speed",
        };
    }

    return {
        tier: "gpu",
        badge: "GPU Recommended",
        summary: "High precision · Best on NVIDIA CUDA GPU",
    };
};

export const getPhraseModeOptions = (t) => [
    { id: "auto", title: t("config_page.transcription.phrase_mode.auto") },
    { id: "manual", title: t("config_page.transcription.phrase_mode.manual") },
];
