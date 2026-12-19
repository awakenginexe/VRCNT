import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import yaml from "js-yaml";

import { getTranslationProviderIcon } from "../translationProviderMetadata.js";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..", "..");
const readSource = (...parts) => fs.readFileSync(path.join(root, ...parts), "utf8");
const LOCALES = ["en", "ja", "ko", "th", "zh-Hans", "zh-Hant"];

const block = (source, marker, end = "}") => {
    const start = source.indexOf(marker);
    assert.notEqual(start, -1, `${marker} is missing`);
    return source.slice(start, source.indexOf(end, start));
};

test("MyMemory is a selectable translator with a generic web icon", async () => {
    const { translator_status } = await import(
        pathToFileURL(path.join(root, "src-ui", "logics", "ui_configs.js")).href
    );
    const entry = translator_status.find((item) => item.id === "MyMemory");

    assert.equal(entry?.label, "MyMemory");
    assert.equal(getTranslationProviderIcon("MyMemory"), "web");
    assert.match(
        readSource("src-ui", "logics", "common", "translationProviderIconSources.js"),
        /web: webIconSource/,
    );
});

test("email and key are optional get/set/delete settings in one provider box", () => {
    const setter = readSource("src-ui", "logics", "configs", "config_page_setter", "ui_config_setter.js");
    for (const [baseName, endpoint] of [["MyMemoryEmail", "mymemory_email"], ["MyMemoryAuthKey", "mymemory_auth_key"]]) {
        const entry = block(setter, `Base_Name: "${baseName}"`);
        assert.match(entry, /logics_template_id: "get_set_delete"/);
        assert.match(entry, new RegExp(`base_endpoint_name: "${endpoint}"`));
    }

    const translation = readSource(
        "src-ui", "views", "app", "config_page", "setting_section", "setting_box", "translation", "Translation.jsx",
    );
    assert.match(translation, /<MyMemory_Box \/>/);
    const box = block(translation, "const MyMemory_Box", "\n};");
    assert.equal((box.match(/<AuthKeyContainer/g) ?? []).length, 2);
    assert.match(box, /config_page\.translation\.mymemory\.email\.label/);
    assert.match(box, /config_page\.translation\.mymemory\.auth_key\.label/);
});

test("an invalid email restores the field and explains why", () => {
    const handler = block(
        readSource("src-ui", "logics", "_useBackendErrorHandling.js"),
        'case "VALIDATION_MYMEMORY_EMAIL":',
        "return;",
    );
    assert.match(handler, /updateMyMemoryEmail\(data\)/);
    assert.match(handler, /common_error\.mymemory_email_invalid/);
});

test("all locales describe the MyMemory fields", () => {
    for (const locale of LOCALES) {
        const data = yaml.load(readSource("locales", `${locale}.yml`));
        const copy = data.config_page.translation.mymemory;

        for (const field of ["email", "auth_key"]) {
            for (const key of ["label", "desc"]) {
                assert.ok(copy?.[field]?.[key]?.trim(), `${locale} mymemory.${field}.${key}`);
            }
        }
        assert.ok(data.common_error.mymemory_email_invalid?.trim(), locale);
    }
});
