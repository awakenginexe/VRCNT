import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync, readdirSync } from "node:fs";
import path from "node:path";

const root = path.resolve(import.meta.dirname, "../../../..");
const readSource = (relativePath) => readFileSync(path.join(root, relativePath), "utf8");

const listFiles = (dir, pattern) => readdirSync(path.join(root, dir), { withFileTypes: true, recursive: true })
    .filter((entry) => entry.isFile() && pattern.test(entry.name))
    .map((entry) => path.relative(root, path.join(entry.parentPath ?? entry.path, entry.name)).replaceAll("\\", "/"));

const stylesheets = listFiles("src-ui/views", /\.(s?css)$/);
const variables = readSource("src-ui/views/app/_index_css/variables.css");
const rootBlock = variables.slice(variables.indexOf(":root {"), variables.indexOf("\n}", variables.indexOf(":root {")));
const token = (name) => rootBlock.match(new RegExp(name + String.raw`:\s*([^;]+);`))?.[1]?.trim();

const sources = [...listFiles("src-ui", /\.(jsx?|s?css)$/).filter((file) => !file.includes("__tests__")), "index.html"];

test("wallpaper system is gone", () => {
    const offenders = sources.filter((file) => /useCustomBackground|BackgroundWallpaperController|--app-bg-image|default_background/.test(readSource(file)));
    assert.deepEqual(offenders, []);
    for (const locale of ["en", "ja", "ko", "th", "zh-Hans", "zh-Hant"]) {
        assert.doesNotMatch(readSource(`locales/${locale}.yml`), /wallpaper/i, locale);
    }
});

test("startup drops the stored wallpaper", () => {
    assert.match(readSource("src-ui/views/app/App.jsx"), /"vrcnt_wallpaper_custom_v1"/);
});
