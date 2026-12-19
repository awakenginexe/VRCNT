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

test("Google Cloud Translation is a selectable translator with the Google icon", async () => {
    const { translator_status, google_cloud_auth_key_url } = await import(
        pathToFileURL(path.join(root, "src-ui", "logics", "ui_configs.js")).href
    );
    const entry = translator_status.find((item) => item.id === "Google_Cloud_API");

    assert.equal(entry?.label, "Google Cloud API");
    assert.equal(entry.is_available, false);
    assert.equal(getTranslationProviderIcon("Google_Cloud_API"), "google");
    assert.match(google_cloud_auth_key_url, /^https:\/\/console\.cloud\.google\.com\//);
});

test("the key is a get/set/delete setting shown with the shared AuthKey field", () => {
    const setter = block(
        readSource("src-ui", "logics", "configs", "config_page_setter", "ui_config_setter.js"),
        'Base_Name: "GoogleCloudAuthKey"',
    );
    assert.match(setter, /logics_template_id: "get_set_delete"/);
    assert.match(setter, /base_endpoint_name: "google_cloud_auth_key"/);

    const translation = readSource(
        "src-ui", "views", "app", "config_page", "setting_section", "setting_box", "translation", "Translation.jsx",
    );
    assert.match(translation, /<GoogleCloudAuthKey_Box \/>/);
    const box = block(translation, "const GoogleCloudAuthKey_Box", "\n};");
    assert.match(box, /<AuthKeyContainer/);
    assert.match(box, /webpage_url=\{google_cloud_auth_key_url\}/);
    assert.match(box, /deleteFunction: deleteGoogleCloudAuthKey/);
});

test("a rejected key restores the field and shows the auth error", () => {
    const handler = block(
        readSource("src-ui", "logics", "_useBackendErrorHandling.js"),
        'case "AUTH_GOOGLE_CLOUD_FAILED":',
        "return;",
    );
    assert.match(handler, /updateGoogleCloudAuthKey\(data\)/);
    assert.match(handler, /common_error\.google_cloud_auth_key_failed_authentication/);
});

test("all locales describe the Google Cloud key and its failure", () => {
    for (const locale of LOCALES) {
        const data = yaml.load(readSource("locales", `${locale}.yml`));
        const copy = data.config_page.translation.google_cloud_auth_key;

        for (const key of ["label", "desc"]) {
            assert.ok(copy?.[key]?.trim(), `${locale} google_cloud_auth_key.${key}`);
        }
        assert.ok(data.common_error.google_cloud_auth_key_failed_authentication?.trim(), locale);
    }
});

test("an unchecked key restores the field and says Google could not be reached", () => {
    const source = fs.readFileSync(
        path.join(root, "src-ui", "logics", "_useBackendErrorHandling.js"),
        "utf8",
    );
    const start = source.indexOf('case "CONNECTION_GOOGLE_CLOUD_FAILED":');
    assert.notEqual(start, -1);
    const handler = source.slice(start, source.indexOf("return;", start));
    assert.match(handler, /updateGoogleCloudAuthKey\(data\)/);
    assert.match(handler, /common_error\.google_cloud_auth_key_unchecked/);

    for (const locale of ["en", "ja", "ko", "th", "zh-Hans", "zh-Hant"]) {
        const data = yaml.load(fs.readFileSync(path.join(root, "locales", `${locale}.yml`), "utf8"));
        assert.ok(data.common_error.google_cloud_auth_key_unchecked?.trim(), locale);
    }
});
