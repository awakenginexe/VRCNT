import assert from "node:assert/strict";
import test from "node:test";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import yaml from "js-yaml";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "../../../../../../");
const load = (...segments) => import(pathToFileURL(path.join(root, ...segments)).href);

const CHINESE_IDS = [
    "breeze-asr-25-int8",
    "chinese-belle-large-v3-turbo-int8",
    "chinese-belle-large-v3-punct-int8",
    "chinese-taiwan-small",
    "chinese-breeze-asr-26-taigi-int8",
    "chinese-cantonese-small",
    "chinese-cantonese-large-v3-turbo",
];

test("Whisper Tuning lists the Chinese models after the Thai ones, one recommended each", async () => {
    const { whisper_thai_weight_type_status, whisper_weight_type_status } = await load("src-ui", "logics", "ui_configs.js");

    const ids = whisper_thai_weight_type_status.map((item) => item.id);
    assert.deepEqual(ids.slice(6), CHINESE_IDS);
    assert.ok(ids.slice(0, 6).every((id) => id.startsWith("thai-")));
    assert.deepEqual(
        whisper_thai_weight_type_status.filter((item) => item.recommended).map((item) => [item.language_family, item.id]),
        [["thai", "thai-thonburian-large-v3-int8"], ["chinese", "breeze-asr-25-int8"]],
    );
    assert.equal(whisper_weight_type_status.some((item) => item.id === "breeze-asr-25-int8"), false);
});

test("Chinese presets, VRAM and badges cover the Chinese models", async () => {
    const utils = await load("src-ui", "views", "app", "main_page", "engines", "engineModelUtils.js");

    assert.deepEqual(
        utils.WHISPER_CHINESE_PRESETS.map((preset) => preset.candidates[0]),
        ["chinese-belle-large-v3-turbo-int8", "breeze-asr-25-int8", "chinese-belle-large-v3-punct-int8"],
    );
    for (const id of CHINESE_IDS) {
        assert.ok(utils.WHISPER_GPU_MEMORY_GB[id] > 0, id);
        assert.equal(utils.getModelSuitability("Whisper Thai", id).tier, "chinese", id);
    }
    assert.equal(utils.getModelSuitability("Whisper Thai", "thai-thonburian-small").tier, "thai");
});

test("the recognition-language lock follows the profile's tuned model", async () => {
    const { getTunedLanguageLock } = await load("src-ui", "views", "app", "main_page", "engines", "engineModelUtils.js");
    const profile = (model) => ({ models: { "Whisper Thai": model } });

    assert.equal(getTunedLanguageLock("Whisper Thai", profile("breeze-asr-25-int8")), "chinese");
    assert.equal(getTunedLanguageLock("Whisper Thai", profile("thai-thonburian-small")), "thai");
    assert.equal(getTunedLanguageLock("Whisper Thai", profile(undefined)), "thai");
    assert.equal(getTunedLanguageLock("Whisper", profile("breeze-asr-25-int8")), null);

    const selector = await readFile(path.join(root, "src-ui/views/app/main_page/main_section/language_selector/LanguageSelector.jsx"), "utf8");
    assert.match(selector, /isChineseOnly \? \["zh"\]/);
});

test("users see the engine as Whisper Tuning in every locale", async () => {
    const { getTranscriptionEngineMetadata } = await load("src-ui", "logics", "common", "transcriptionEngineMetadata.js");
    assert.equal(getTranscriptionEngineMetadata("Whisper Thai").displayName, "Whisper Tuning");

    for (const locale of ["en", "ja", "ko", "th", "zh-Hans", "zh-Hant"]) {
        const data = yaml.load(await readFile(path.join(root, "locales", `${locale}.yml`), "utf8"));
        const box = data.config_page.transcription.whisper_thai;
        assert.match(box.label, /Whisper Tuning/, locale);
        for (const key of ["language_thai", "language_chinese", "recommended"]) assert.ok(box[key], `${locale} ${key}`);
        assert.ok(data.main_page.language_panels.whisper_tuning_chinese_hint, locale);
        for (const key of ["fast", "balanced", "best"]) {
            assert.ok(data.main_page.models_hub[`chinese_${key}_title`], `${locale} ${key}`);
            assert.ok(data.main_page.models_hub[`chinese_${key}_detail`], `${locale} ${key}`);
        }
    }
});
