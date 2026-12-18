import assert from "node:assert/strict";
import test from "node:test";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import yaml from "js-yaml";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../../../../..");
const read = (...parts) => readFile(path.join(root, ...parts), "utf8");
const importFrom = (...parts) => import(pathToFileURL(path.join(root, ...parts)).href);
const LOCALES = ["en", "ja", "ko", "th", "zh-Hans", "zh-Hant"];
const SOURCES = [
    { prefix: "mic", Base: "Mic" },
    { prefix: "speaker", Base: "Speaker" },
];

const settingBlock = (source, id) => {
    const start = source.indexOf(`id: "${id}"`);
    assert.notEqual(start, -1, `${id} setting is missing`);
    return source.slice(start, source.indexOf("}", start));
};

test("phrase mode is a backend-synced setting that defaults to auto", async () => {
    const setter = await read("src-ui", "logics", "configs", "config_page_setter", "ui_config_setter.js");

    for (const { prefix, Base } of SOURCES) {
        const start = setter.indexOf(`Base_Name: "${Base}PhraseMode"`);
        assert.notEqual(start, -1);
        const entry = setter.slice(start, setter.indexOf("}", start));
        assert.match(entry, /default_value: "auto"/);
        assert.match(entry, new RegExp(`base_endpoint_name: "${prefix}_phrase_mode"`));
    }
});

test("phrase mode options are Auto then Manual", async () => {
    const { getPhraseModeOptions } = await importFrom(
        "src-ui", "views", "app", "main_page", "engines", "engineModelUtils.js",
    );
    const t = (key) => `<${key}>`;

    assert.deepEqual(getPhraseModeOptions(t), [
        { id: "auto", title: "<config_page.transcription.phrase_mode.auto>" },
        { id: "manual", title: "<config_page.transcription.phrase_mode.manual>" },
    ]);
});

test("main-page cards show the mode and lock the timeout fields in Auto", async () => {
    for (const file of ["SpeechRecognitionCards.jsx", "EnginesWorkspace.jsx"]) {
        const source = await read("src-ui", "views", "app", "main_page", "engines", file);

        for (const { prefix, Base } of SOURCES) {
            const mode = settingBlock(source, `${prefix}-phrase-mode`);
            assert.match(mode, new RegExp(`value: current${Base}PhraseMode\\.data`), file);
            assert.match(mode, new RegExp(`onChange: set${Base}PhraseMode`), file);
            for (const field of ["record-timeout", "phrase-timeout"]) {
                assert.match(
                    settingBlock(source, `${prefix}-${field}`),
                    new RegExp(`disabled: current${Base}PhraseMode\\.data === "auto"`),
                    `${file} ${prefix}-${field}`,
                );
            }
            assert.doesNotMatch(settingBlock(source, `${prefix}-max-words`), /disabled:/, file);
        }
    }
});

test("settings page shows the mode and locks the timeout fields in Auto", async () => {
    const source = await read(
        "src-ui", "views", "app", "config_page", "setting_section", "setting_box", "transcription", "Transcription.jsx",
    );

    for (const { prefix, Base } of SOURCES) {
        assert.match(source, new RegExp(`<${Base}PhraseMode_Box />`));
        for (const field of ["record_timeout", "phrase_timeout"]) {
            const start = source.indexOf(`dropdown_id="${prefix}_${field}"`);
            assert.notEqual(start, -1);
            const element = source.slice(start, source.indexOf("/>", start));
            assert.match(element, new RegExp(`is_disabled=\\{current${Base}PhraseMode\\.data === "auto"\\}`));
        }
    }
});

test("all locales name the phrase mode and its two choices", async () => {
    for (const locale of LOCALES) {
        const data = yaml.load(await read("locales", `${locale}.yml`));
        const phraseMode = data.config_page.transcription.phrase_mode;

        for (const key of ["label", "desc", "auto", "manual"]) {
            assert.equal(typeof phraseMode?.[key], "string", `${locale} phrase_mode.${key}`);
            assert.ok(phraseMode[key].trim().length > 0, `${locale} phrase_mode.${key}`);
        }
    }
});
