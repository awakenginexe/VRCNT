import assert from "node:assert/strict";
import test from "node:test";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import yaml from "js-yaml";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../../../../..");
const importFrom = (...parts) => import(pathToFileURL(path.join(root, ...parts)).href);
const LOCALES = ["en", "ja", "ko", "th", "zh-Hans", "zh-Hant"];
const TUNED_KEY = "config_page.transcription.whisper_tuned_for.zh_tw";

test("Breeze ASR 25 is in the Whisper catalog with a tuned-for label key", async () => {
    const { whisper_weight_type_status } = await importFrom("src-ui", "logics", "ui_configs.js");
    const breeze = whisper_weight_type_status.find((item) => item.id === "breeze-asr-25-int8");

    assert.ok(breeze);
    assert.equal(breeze.capacity, "1.56GB");
    assert.equal(breeze.label, "Breeze ASR 25 INT8");
    assert.equal(breeze.tuned_for_key, TUNED_KEY);
});

test("Whisper weight titles append the tuned-for label only for tuned models", async () => {
    const { getWhisperWeightTitle, WHISPER_GPU_MEMORY_GB } = await importFrom(
        "src-ui", "views", "app", "main_page", "engines", "engineModelUtils.js",
    );
    const t = (key) => `<${key}>`;

    assert.equal(
        getWhisperWeightTitle({ id: "breeze-asr-25-int8", label: "Breeze ASR 25 INT8", tuned_for_key: TUNED_KEY }, t),
        `Breeze ASR 25 INT8 · <${TUNED_KEY}>`,
    );
    assert.equal(getWhisperWeightTitle({ id: "small" }, t), "small");
    assert.equal(getWhisperWeightTitle({ id: "x", display_name: "Shown" }, t), "Shown");
    assert.equal(WHISPER_GPU_MEMORY_GB["breeze-asr-25-int8"], 2);
});

test("every surface that lists Whisper weights uses the shared title helper", async () => {
    for (const file of [
        ["src-ui", "views", "app", "main_page", "engines", "EnginesWorkspace.jsx"],
        ["src-ui", "views", "app", "main_page", "models", "ModelsHub.jsx"],
        ["src-ui", "views", "app", "config_page", "setting_section", "setting_box", "transcription", "Transcription.jsx"],
    ]) {
        const source = await readFile(path.join(root, ...file), "utf8");
        assert.match(source, /getWhisperWeightTitle\(/, file.at(-1));
    }
});

test("every locale has the Taiwan tuned-for label", async () => {
    for (const locale of LOCALES) {
        const data = yaml.load(await readFile(path.join(root, "locales", `${locale}.yml`), "utf8"));
        const value = TUNED_KEY.split(".").reduce((node, key) => node?.[key], data);
        assert.equal(typeof value, "string", locale);
        assert.ok(value.length > 0, locale);
    }
});
